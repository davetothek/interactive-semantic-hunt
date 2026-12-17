"""The Search view of the window: a query, its results, and a preview.

A search runs on one daemon thread, as in the TUI, with a generation
stamp on each query, so a keystroke never waits behind a query nobody
wants.
"""

import asyncio
import logging
from typing import Any

from nicegui import ui

from ish.application.filters import parse_query
from ish.domain.match import Match
from ish.interfaces.format import display_path, preview_title, symbol_of
from ish.interfaces.gui.home import Home, needs_login
from ish.interfaces.worker import DaemonWorker

log = logging.getLogger("ish.gui")

PLACEHOLDER = "Search, or narrow with lang:cpp type:doc under:/src/"


class SearchView:
    """Search the side the window reads, and preview the marked result."""

    def __init__(self, home: Home, *, debounce: float) -> None:
        self.home = home
        self.debounce = debounce
        self._searcher = DaemonWorker("ish-gui-search")
        # Which query is the current one. A thread asks, because a
        # query handed to it cannot be called back.
        self._generation = 0
        self.results: list[Match] = []
        self.selected = -1
        self._rows: list[Any] = []

    def build(self) -> None:
        """Add the widgets of the view to the page."""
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
        self.home.filters_row("search")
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

    async def search(self, text: str | None) -> None:
        """Search for *text* once the person stops typing."""
        self._generation += 1
        mine = self._generation
        await asyncio.sleep(self.debounce)
        if mine == self._generation:
            await self.search_now(text or "", mine)

    async def search_now(self, text: str, generation: int | None = None) -> None:
        """Search for *text* at once, and show the results of the newest query."""
        home = self.home
        if generation is None:
            self._generation += 1
            generation = self._generation
        text = f"{home.filter_words()} {text}".strip()
        if not home.stored and not home.remote_on:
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
            home.status.set_text(f"The search failed: {exc}")
            if home.remote_on and needs_login(exc):
                home.ask_sign_in()
            return
        if found is None or generation != self._generation:
            return
        results, total = found
        self.show_results(results, scored=bool(words))
        shown = len(results)
        remote = home.remote if home.remote_on else None
        if remote is not None:
            home.status.set_text(
                f"{shown} results from {remote.host}"
                if words
                else f"Type to search {remote.host}"
            )
            return
        counted = f"{shown} results" if words else f"{shown} of {total} chunks"
        home.status.set_text(f"{counted}. {home.note}" if home.note else counted)

    def _find_if_current(
        self, generation: int, text: str, ranked: bool
    ) -> tuple[list[Match], int] | None:
        """Search or list, unless a later keystroke has replaced this query."""
        home = self.home
        if generation != self._generation:
            return None
        remote = home.remote if home.remote_on else None
        if remote is not None:
            # The server lists nothing without words to search for.
            found = remote.find(text, home.limit) if ranked else []
            return found, len(found)
        # Read what is stored. A search that refreshed first would index
        # the tree, which only Refresh does.
        if ranked:
            found = list(home.session.search(text, home.limit, stored=True))
            return found, len(found)
        chunks = home.session.chunks(text, stored=True)
        return [Match(c, 0.0) for c in chunks[: home.limit]], len(chunks)

    def forget(self, *, tree: bool) -> None:
        """For a new *tree*, drop the query in flight and show no result.

        For a new side, keep the results until the next search replaces them.
        """
        if tree:
            self._generation += 1
            self.show_results([], scored=False)

    def show_results(self, results: list[Match], *, scored: bool) -> None:
        """Fill the list with *results*, and preview the first one."""
        session = self.home.session
        self.results = results
        self._rows = []
        self.listing.clear()
        with self.listing:
            for index, (chunk, score) in enumerate(results):
                shown = display_path(
                    chunk.path, session.path, session.files, openable=False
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
        session = self.home.session
        self.preview_title.set_text(
            preview_title(chunk, display_path(chunk.path, session.path, session.files))
        )
        self.preview.set_content(self.home.source_html(chunk))

    def move(self, delta: int) -> None:
        """Move the mark by *delta* without taking focus from the query."""
        if self.results:
            last = len(self.results) - 1
            self.select(max(0, min(last, self.selected + delta)))

    def complete(self) -> None:
        """Finish the filter word the query ends in, and name the other choices."""
        session = self.home.session
        text = self.query.value or ""
        grown = session.complete(text)
        if grown != text:
            self.query.set_value(grown)
        choices = session.candidates(grown)
        if choices:
            ui.notify("  ".join(choices))

    def open_selected(self) -> None:
        """Open the marked result in the editor, at its first line."""
        if 0 <= self.selected < len(self.results):
            self.home.open_in_editor(self.results[self.selected].chunk)

    def copy_path(self) -> None:
        """Copy the marked result as ``path:line``, the way an editor reads it."""
        if 0 <= self.selected < len(self.results):
            chunk = self.results[self.selected].chunk
            ui.clipboard.write(f"{chunk.path}:{chunk.start_line}")
            ui.notify("Copied")

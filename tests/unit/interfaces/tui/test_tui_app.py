"""Test the interactive TUI by driving it headless.

Use Textual's pilot so every assertion runs against a real mounted DOM.
A fake search use case keeps the tests free of a model and a daemon.
"""

import asyncio
import re
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest
from pygments.styles import get_style_by_name
from textual.binding import Binding
from textual.filter import Monochrome, NoColor
from textual.pilot import Pilot
from textual.widgets import Input, OptionList, Static

from ish.application.files import Files
from ish.application.filters import Filters
from ish.application.progress import EMBED, Progress
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.interfaces.cli.terminal import tui_theme
from ish.interfaces.palettes import InkStyle, PaperStyle
from ish.interfaces.places import short_path
from ish.interfaces.python.api import Reach
from ish.interfaces.tui import app as tui_app
from ish.interfaces.tui.app import IshApp, ResultList, StatusLine
from ish.interfaces.tui.source import Source
from ish.interfaces.tui.theme import DARK_SYNTAX, LIGHT_SYNTAX, NO_TEXT
from ish.settings import Settings, load_settings, user_config_path
from tests.unit.interfaces.tui.fakes import (
    FakeSession,
    _idle,
    _ready,
    _until,
    chunk,
    drawn_parts,
    empty_text,
    row_text,
    status_text,
    two_files,
    unreadable,
)


def run(coro):
    """Run one async body. The suite has no asyncio plugin."""
    return asyncio.run(coro)


class HeldDebounce:
    """Stand in for asyncio in the picker module, with a debounce the test ends.

    The debounce of the picker waits on `asyncio.sleep`. Here a sleep of
    the debounce waits on a gate, so the test decides when the debounce
    ends, not the clock. A slow runner then cannot end the debounce
    between two keys. A sleep of another length sleeps as asyncio does,
    and every other name comes from asyncio.
    """

    def __init__(self, debounce: float) -> None:
        self.debounce = debounce
        self.gate = asyncio.Event()

    async def sleep(self, delay: float) -> None:
        if delay != self.debounce:
            await asyncio.sleep(delay)
            return
        await self.gate.wait()

    def __getattr__(self, name: str) -> object:
        return getattr(asyncio, name)


def hold_debounce(monkeypatch: pytest.MonkeyPatch, app: IshApp) -> HeldDebounce:
    """Hold the debounce of *app* until the test opens the gate."""
    held = HeldDebounce(app.debounce)
    monkeypatch.setattr(tui_app, "asyncio", held)
    return held


def record_searches(app: IshApp, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each query that the picker gives to its search worker.

    A query reaches the worker after the picker handles its key. The
    worker cancels the one before it at that time, so the list tells
    when the last key has arrived.
    """
    asked: list[str] = []
    search = app.do_search

    def recording(query: str):
        asked.append(query)
        return search(query)

    monkeypatch.setattr(app, "do_search", recording)
    return asked


def preview_content(app: IshApp):
    """Read whatever the preview pane currently holds."""
    return app.query_one("#preview-pane", Static).content


def preview_style(app: IshApp):
    """Return the Pygments style class the preview reads the source in."""
    return preview_content(app).syntax._theme._pygments_style_class


def preview_text(app: IshApp) -> str:
    """Read the preview pane as plain text: a source, or a message."""
    content = preview_content(app)
    if isinstance(content, Source):
        return "\n".join(content.plain(200))
    return str(content)


def count_of(app: IshApp) -> str:
    """Read the count and time of a search, on the border of the query box."""
    return app.query_one("#search-box").border_subtitle or ""


def filters_shown(app: IshApp) -> str:
    """Read the filters beside the query, or nothing when none shows."""
    chip = app.query_one("#filters", Static)
    return str(chip.content) if chip.display else ""


class TestStartup:
    """Verify the state the user meets when the index finishes."""

    def test_input_is_enabled_and_focused(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                field = app.query_one(Input)
                assert field.disabled is False
                assert field.has_focus is True

        run(body())

    def test_every_chunk_is_listed(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert app.query_one(OptionList).option_count == 2

        run(body())

    def test_listing_shows_no_score(self) -> None:
        """Nothing has been searched, so a score would be meaningless."""
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                label = row_text(app, 0)
                assert "alpha" in label
                assert "━" not in label

        run(body())

    def test_empty_index_reports_it(self) -> None:
        app = IshApp(FakeSession(chunks=[]), Path("."))

        async def body():
            async with app.run_test():
                await _until(lambda: empty_text(app))
                assert empty_text(app) == "The index holds no chunk yet."
                assert preview_text(app) == ""

        run(body())


class TestSearching:
    """Verify the typing path."""

    def test_typing_runs_one_debounced_search(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Five keystrokes make one search.

        Hold the debounce while the keys arrive, and read it twice:
        nothing is searched while it holds, and the whole word is
        searched once it ends. The test ends the debounce, so the speed
        of the runner does not change the result.
        """
        fake = FakeSession()
        app = IshApp(fake, Path("."))
        debounce = hold_debounce(monkeypatch, app)
        asked = record_searches(app, monkeypatch)

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _until(lambda: asked[-1:] == ["alpha"])
                assert fake.queries == []

                debounce.gate.set()
                await asyncio.wait_for(app.workers.wait_for_complete(), 5.0)
                assert fake.queries == ["alpha"]

        run(body())

    def test_results_show_a_score(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _idle(app)
                # 0.91 fills five cells of five.
                assert row_text(app, 0).endswith(" ━━━━━")

        run(body())

    def test_clearing_restores_the_full_listing(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _idle(app)
                assert app.query_one(OptionList).option_count == 1

                for _ in range(5):
                    await pilot.press("backspace")
                await _idle(app)

                options = app.query_one(OptionList)
                assert options.option_count == 2
                assert "━" not in row_text(app, 0)

        run(body())


class TestPreview:
    """Verify the pane beside the list."""

    def test_preview_follows_the_highlight(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("down")
                await pilot.pause()
                assert app.query_one(OptionList).highlighted == 1

        run(body())

    def test_preview_uses_the_chunk_language(self) -> None:
        """A non-Python chunk must not be highlighted as Python."""
        app = IshApp(
            FakeSession(chunks=[chunk("Intro", language="markdown")]), Path(".")
        )

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                syntax = preview_content(app).syntax
                assert syntax.lexer.name.lower() == "markdown"

        run(body())

    def test_preview_reads_a_file_in_the_configured_encoding(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "legacy.py"
        source.write_bytes("# blåbær\nx = 1\n".encode("cp1252"))
        held = Chunk(source, "", "function", "python", "x", 1, 2)
        session = FakeSession(chunks=[held], settings=Settings(encodings=("cp1252",)))
        app = IshApp(session, Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert preview_content(app).code == "# blåbær\nx = 1\n"

        run(body())

    def test_out_of_range_index_is_ignored(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                app._update_preview(99)
                app._update_preview(-1)

        run(body())

    def test_a_slide_previews_the_text_its_parser_gives(self) -> None:
        """A slide has no lines of its file to show."""
        from ish.domain.location import SlideRange

        slide = Chunk(
            Path("deck.pptx"), "", "slide", "pptx", "s", 1, 1, SlideRange(1, 1)
        )
        session = FakeSession(chunks=[slide])
        session.parsed["s"] = "Watchdog timer\n"
        app = IshApp(session, Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert preview_content(app).code == "Watchdog timer\n"

        run(body())

    def test_a_slide_its_parser_cannot_read_says_why(self) -> None:
        from ish.domain.location import SlideRange

        slide = Chunk(
            Path("deck.pptx"), "", "slide", "pptx", "s", 1, 1, SlideRange(1, 1)
        )
        app = IshApp(FakeSession(chunks=[slide]), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert "deck.pptx#slide=1 is in a file that is not text" in (
                    preview_content(app).code
                )

        run(body())


class TestSelection:
    """Verify what the app hands back to the shell."""

    def test_selecting_exits_with_the_chunk(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("enter")
                await pilot.pause()

        run(body())
        assert app.return_value is not None
        selected, score = app.return_value
        assert selected.symbol == "alpha"
        assert isinstance(score, float)


class TestIndexFailure:
    """Verify that a backend failure is shown, not swallowed."""

    def test_error_reaches_the_preview_pane(self) -> None:
        app = IshApp(FakeSession(fail="Cannot reach Ollama"), Path("."))

        async def body():
            async with app.run_test():
                await _until(lambda: "Cannot reach Ollama" in preview_text(app))
                assert "Cannot reach Ollama" in preview_text(app)

        run(body())

    def test_typing_after_a_failure_searches_nothing(self) -> None:
        """Searching a dead index would only produce more errors."""
        fake = FakeSession(fail="boom")
        app = IshApp(fake, Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _until(lambda: "boom" in preview_text(app))
                await pilot.press(*"alpha")
                await _idle(app)
                assert fake.queries == []

        run(body())

    def test_the_error_stays_on_screen_while_typing(self) -> None:
        """Whatever is typed, the reason must remain readable."""
        app = IshApp(FakeSession(fail="Cannot reach Ollama"), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _until(lambda: "Cannot reach Ollama" in preview_text(app))
                await pilot.press(*"alpha")
                await _idle(app)
                assert "Cannot reach Ollama" in preview_text(app)

        run(body())


class TestLimit:
    """Verify the configured result limit reaches the use case."""

    def test_limit_is_forwarded(self) -> None:
        captured: list[int] = []

        class Recording(FakeSession):
            def search(self, query: str, limit: int = 5):
                captured.append(limit)
                return super().search(query, limit)

        app = IshApp(Recording(), Path("."), limit=17)

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"a")
                await _idle(app)

        run(body())
        assert captured == [17]


@pytest.mark.parametrize("key", ["escape"])
def test_escape_quits(key: str) -> None:
    app = IshApp(FakeSession(), Path("."))

    async def body():
        async with app.run_test() as pilot:
            await _ready(app, pilot)
            await pilot.press(key)
            await pilot.pause()

    run(body())


class TestKeyboardNavigation:
    """Verify fzf-style keys while the query field keeps focus."""

    def _navigate(self, keys: list[str]):
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                for key in keys:
                    await pilot.press(key)
                await pilot.pause()
                return (
                    app.query_one(OptionList).highlighted,
                    app.query_one(Input).has_focus,
                )

        return run(body())

    def test_down_moves_the_highlight(self) -> None:
        highlighted, focused = self._navigate(["down"])
        assert highlighted == 1
        assert focused is True, "the query field must keep focus"

    def test_up_moves_back(self) -> None:
        assert self._navigate(["down", "up"])[0] == 0

    def test_ctrl_n_and_ctrl_p(self) -> None:
        assert self._navigate(["ctrl+n"])[0] == 1
        assert self._navigate(["ctrl+n", "ctrl+p"])[0] == 0

    def test_highlight_stops_at_the_ends(self) -> None:
        assert self._navigate(["up", "up", "up"])[0] == 0
        assert self._navigate(["down"] * 9)[0] == 1

    def test_navigation_on_an_empty_list_is_safe(self) -> None:
        app = IshApp(FakeSession(chunks=[]), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _until(lambda: empty_text(app) == "The index holds no chunk yet.")
                await pilot.press("down")
                await pilot.pause()

        run(body())

    def test_enter_selects_the_highlighted_result(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("down")
                await pilot.press("enter")
                await pilot.pause()

        run(body())
        assert app.return_value is not None
        assert app.return_value[0].symbol == "beta"

    def test_enter_with_nothing_highlighted_does_not_exit(self) -> None:
        app = IshApp(FakeSession(chunks=[]), Path("."))

        async def body():
            async with app.run_test():
                await _until(lambda: empty_text(app) == "The index holds no chunk yet.")
                app._choose(None)
                app._choose(99)

        run(body())
        assert app.return_value is None


def test_selecting_in_the_list_exits() -> None:
    """The user may also move focus into the list and press enter there."""
    app = IshApp(FakeSession(), Path("."))

    async def body():
        async with app.run_test() as pilot:
            await _ready(app, pilot)
            app.query_one(OptionList).focus()
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()

    run(body())
    assert app.return_value is not None
    assert app.return_value[0].symbol == "alpha"


class TestInlineFilters:
    """Verify filters typed into the query itself."""

    def _mixed(self) -> FakeSession:
        return FakeSession(
            chunks=[
                chunk("alpha"),
                chunk("alpha_doc", language="markdown", line=5),
            ]
        )

    def test_lang_narrows_the_results(self) -> None:
        fake = self._mixed()
        app = IshApp(fake, Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"lang:markdown alpha")
                await _idle(app)
                return [c.symbol for c, _ in app._current_results]

        assert run(body()) == ["alpha_doc"]

    def test_the_filter_is_stripped_before_searching(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The embedder must see the words, not the narrowing.

        Hold the debounce until the last key has arrived, so a slow key
        cannot start a search for a prefix.
        """
        fake = self._mixed()
        app = IshApp(fake, Path("."))
        debounce = hold_debounce(monkeypatch, app)
        asked = record_searches(app, monkeypatch)
        typed = "lang:markdown alpha"

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*typed)
                await _until(lambda: asked[-1:] == [typed])
                debounce.gate.set()
                await asyncio.wait_for(app.workers.wait_for_complete(), 5.0)

        run(body())
        assert fake.queries[-1] == "alpha"
        assert all("lang:" not in query for query in fake.queries)

    def test_under_narrows_by_path(self) -> None:
        fake = FakeSession(
            chunks=[
                Chunk(
                    path=Path("/proj/src/a.py"),
                    text="x",
                    kind="function",
                    language="python",
                    symbol="thing",
                    start_line=1,
                    end_line=1,
                ),
                Chunk(
                    path=Path("/proj/docs/b.py"),
                    text="x",
                    kind="function",
                    language="python",
                    symbol="thing",
                    start_line=1,
                    end_line=1,
                ),
            ]
        )
        app = IshApp(fake, Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"under:/proj/docs/ thing")
                await _idle(app)
                return [str(c.path) for c, _ in app._current_results]

        assert run(body()) == ["/proj/docs/b.py"]

    def test_a_filter_alone_lists_what_it_allows(self) -> None:
        """No words left, so show every chunk the filter permits."""
        fake = self._mixed()
        app = IshApp(fake, Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"lang:markdown")
                await _idle(app)
                return (
                    [c.symbol for c, _ in app._current_results],
                    fake.queries,
                )

        symbols, queries = run(body())
        assert symbols == ["alpha_doc"]
        # The finished line asks nothing, so it must not have searched. A
        # slow keystroke may have searched a prefix such as "lang".
        assert "" not in queries

    def test_active_filters_are_shown(self) -> None:
        app = IshApp(self._mixed(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"lang:markdown alpha")
                await _idle(app)
                return filters_shown(app)

        assert "markdown" in run(body())

    def test_clearing_the_filter_clears_the_display(self) -> None:
        """Only the count remains once no filter narrows the view."""
        app = IshApp(self._mixed(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"lang:markdown")
                await _idle(app)
                for _ in range(len("lang:markdown")):
                    await pilot.press("backspace")
                await _idle(app)
                return filters_shown(app), count_of(app)

        shown, counted = run(body())
        assert shown == ""
        assert counted == "2 chunks"

    def test_a_value_under_refuses_does_not_crash(self) -> None:
        """`under:a|b` is a value that `under` refuses."""
        app = IshApp(self._mixed(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"under:a|b")
                await _idle(app)

        run(body())


class TestIndexProgress:
    """Verify the interface says what it is doing while it indexes.

    A first index runs for minutes. Without a message, a working
    interface is indistinguishable from one that has hung.
    """

    def test_progress_reaches_the_pane(self) -> None:
        """Hold the index open until the message has been observed."""
        release = threading.Event()

        class Held(FakeSession):
            def refresh(self, on_progress=None):
                if on_progress:
                    on_progress(Progress(EMBED, done=120, total=274))
                # Wait rather than sleep, so the test never races a clock.
                release.wait(timeout=5)
                return len(self._chunks)

            def reach(self):
                return Reach()

        app = IshApp(Held(), Path("."))
        seen: list[str] = []

        async def body():
            async with app.run_test() as pilot:
                for _ in range(250):
                    await asyncio.sleep(0.02)
                    seen.append(preview_text(app))
                    if any("120 of 274" in text for text in seen):
                        break
                release.set()
                # Let the index open and the list settle, so the window
                # closes with no message of the list on its way.
                await _ready(app, pilot)
                await pilot.pause()

        run(body())
        assert any("120 of 274" in text for text in seen)

    def test_a_message_is_shown_before_any_progress(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test():
                return preview_text(app)

        assert run(body()).strip() != ""

    def test_progress_gives_way_to_the_results(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                return preview_text(app)

        assert "Embedding" not in run(body())


class TestQueryLineFilters:
    """Verify filters typed into the query line of the TUI."""

    @staticmethod
    def _mixed() -> list[Chunk]:
        code = chunk("alpha")
        doc = Chunk(
            path=Path("README.md"),
            text="alpha is the first",
            kind="section",
            language="markdown",
            symbol="alpha",
            start_line=1,
            end_line=2,
        )
        return [code, doc]

    def test_type_narrows_the_results(self) -> None:
        app = IshApp(FakeSession(self._mixed()), Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"type:doc alpha")
                await _idle(app)
                shown = [c.path.name for c, _ in app._current_results]
                assert shown == ["README.md"]

        run(body())

    def test_the_filter_is_kept_out_of_the_query(self) -> None:
        """The embedder must see the question, not how it was narrowed."""
        fake = FakeSession(self._mixed())
        app = IshApp(fake, Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"type:doc alpha")
                await _idle(app)
                assert fake.queries[-1] == "alpha"

        run(body())

    def test_the_active_filter_is_shown(self) -> None:
        app = IshApp(FakeSession(self._mixed()), Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"type:doc alpha")
                await _idle(app)
                assert "doc" in filters_shown(app)

        run(body())

    def test_a_command_line_filter_still_applies(self) -> None:
        """A narrowing passed as --type holds until the query overrides it."""
        app = IshApp(
            FakeSession(self._mixed(), filters=Filters(type=("doc",))), Path(".")
        )

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _idle(app)
                assert [c.path.name for c, _ in app._current_results] == ["README.md"]

        run(body())

    def test_the_query_line_overrides_the_command_line(self) -> None:
        app = IshApp(
            FakeSession(self._mixed(), filters=Filters(type=("doc",))), Path(".")
        )

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"type:code alpha")
                await _idle(app)
                assert [c.path.name for c, _ in app._current_results] == ["mod.py"]

        run(body())


class TestListingIsCapped:
    """Verify the listing mounts a page, not the whole index.

    One widget per chunk costs seconds on a large tree: 11,543 chunks
    took 2.4 s before the first keystroke.
    """

    @staticmethod
    def _many(count: int) -> list[Chunk]:
        return [chunk(f"sym{i}", line=i + 1) for i in range(count)]

    def test_startup_mounts_at_most_the_limit(self) -> None:
        app = IshApp(FakeSession(self._many(500)), Path("."), limit=25)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert len(app._current_results) == 25

        run(body())

    def test_the_header_says_how_many_there_are(self) -> None:
        app = IshApp(FakeSession(self._many(500)), Path("."), limit=25)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert count_of(app) == "25 of 500 chunks"

        run(body())

    def test_a_short_listing_shows_only_its_size(self) -> None:
        app = IshApp(FakeSession(self._many(3)), Path("."), limit=25)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert count_of(app) == "3 chunks"

        run(body())

    def test_clearing_the_query_stays_capped(self) -> None:
        app = IshApp(FakeSession(self._many(500)), Path("."), limit=25)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"sym1")
                await _idle(app)
                for _ in range(4):
                    await pilot.press("backspace")
                await _idle(app)
                assert len(app._current_results) == 25

        run(body())

    def test_the_filter_is_still_described(self) -> None:
        app = IshApp(FakeSession(self._many(500)), Path("."), limit=25)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"lang:python")
                await _idle(app)
                assert "lang: python" in filters_shown(app)
                assert count_of(app) == "25 of 500 chunks"

        run(body())


class TestStaleWorkIsDropped:
    """Verify that typing does not queue searches nobody wants.

    Cancelling the task that waits on a thread does not stop the thread,
    so without a check every keystroke's work runs to the end and the
    newest query waits behind all of it.
    """

    class Slow:
        """A use case whose search waits for the test to release it."""

        def also_searched(self, query):
            return None

        def encodings_of(self, path: Path, chunk: Chunk | None = None):
            return self.settings.encodings

        refresh_waits = False

        def hang_up(self) -> None:
            """Hold no call of a daemon."""

        def __init__(self, held: bool = False) -> None:
            self.filled = False
            self.release = threading.Event()
            if not held:
                self.release.set()
            self.settings = Settings()
            self.files = Files()
            self.begun: list[str] = []
            self._chunks = [chunk(f"sym{i}") for i in range(5)]

        def credit_of(self, path):
            return ""

        def page_of(self, chunk):
            return ""

        def kind_of(self, chunk):
            return "code"

        def refresh_pending(self):
            return nullcontext()

        def refresh(self, on_progress=None):
            self.filled = True
            return len(self._chunks)

        def reach(self):
            return Reach()

        def filters_of(self, query=""):
            return Filters()

        def chunks(self, query=""):
            return self._chunks if self.filled else []

        def search(self, query, limit=5):
            self.begun.append(query)
            self.release.wait(10.0)
            return [Match(c, 0.5) for c in self._chunks[:limit]]

        def warm(self) -> None:
            return None

        def close(self) -> None:
            return None

    def test_typing_faster_than_the_debounce_searches_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A burst inside one debounce is one search, not eight.

        Hold the debounce until the last key reaches the search worker.
        The test ends the debounce, so a slow runner cannot end it
        between two keys.
        """
        slow = self.Slow()
        app = IshApp(slow, Path("."), limit=5)
        debounce = hold_debounce(monkeypatch, app)
        asked = record_searches(app, monkeypatch)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"abcdefgh")
                await _until(lambda: asked[-1:] == ["abcdefgh"])
                debounce.gate.set()
                await asyncio.wait_for(app.workers.wait_for_complete(), 5.0)

        run(body())
        assert slow.begun == ["abcdefgh"]

    def test_most_overlapping_work_is_dropped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only what is still wanted when a thread is free gets done.

        The first search holds the one search thread until the test opens
        the gate. Each later key queues its work behind it. The gate opens
        after the last key has queued, so the number of searches that
        begin depends on the order of events, not on the clock.
        """
        slow = self.Slow(held=True)
        app = IshApp(slow, Path("."), limit=5, debounce_ms=0)
        queued: list[str] = []
        off_loop = app._off_loop

        def recording(function, generation, query):
            queued.append(query)
            return off_loop(function, generation, query)

        monkeypatch.setattr(app, "_off_loop", recording)
        text = "abcdefghij"

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(text[0])
                await _until(lambda: slow.begun == [text[0]])
                await pilot.press(*text[1:])
                await _until(lambda: queued[-1:] == [text])
                slow.release.set()
                await asyncio.wait_for(app.workers.wait_for_complete(), 5.0)

        run(body())
        # The first search was already running. Of the queued work, only
        # the last query is still wanted when the thread is free.
        assert len(slow.begun) < len(text)
        assert slow.begun[-1] == text

    def test_the_search_runs_on_one_daemon_thread(self) -> None:
        """One thread, because the backend serves one request at a time.

        A daemon, because exit must never wait for a request in flight.
        """
        app = IshApp(self.Slow(), Path("."), limit=5)
        assert app._searcher._thread.daemon
        assert app._searcher._thread.is_alive()

    def test_out_of_date_work_returns_nothing(self) -> None:
        app = IshApp(self.Slow(), Path("."), limit=5)
        app._generation = 7
        assert app._search_if_current(6, "old") is None
        assert app._listing_if_current(6, "") is None

    def test_current_work_is_done(self) -> None:
        app = IshApp(self.Slow(), Path("."), limit=5)
        app._generation = 7
        assert app._search_if_current(7, "now") is not None
        assert app._listing_if_current(7, "") is not None


class TestQuittingIsImmediate:
    """Verify the interface closes while work is still in flight.

    A thread pool registers an exit hook that joins its threads however
    it is shut down, so an embedding in flight held the whole process
    open. Every thread the interface starts is a daemon for that reason.
    """

    class Blocking:
        """A use case whose calls do not return in the life of a test."""

        def encodings_of(self, path: Path, chunk: Chunk | None = None):
            return self.settings.encodings

        refresh_waits = False

        def hang_up(self) -> None:
            """Hold no call of a daemon."""

        def __init__(self) -> None:
            self.entered = threading.Event()
            self.settings = Settings()

        def credit_of(self, path):
            return ""

        def page_of(self, chunk):
            return ""

        def kind_of(self, chunk):
            return "code"

        def refresh_pending(self):
            return nullcontext()

        def refresh(self, on_progress=None):
            if on_progress is not None:
                on_progress(Progress(EMBED, done=1, total=100000))
            self.entered.set()
            time.sleep(30)
            return 0

        def reach(self):
            return Reach()

        def filters_of(self, query=""):
            return Filters()

        def chunks(self, query=""):
            return []

        def search(self, query, limit=5):
            self.entered.set()
            time.sleep(30)
            return []

        def warm(self) -> None:
            return None

        def close(self) -> None:
            return None

    def test_every_worker_thread_is_a_daemon(self) -> None:
        """Nothing the interface starts may outlive the wish to leave."""
        blocking = self.Blocking()
        app = IshApp(blocking, Path("."), limit=5, debounce_ms=10)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _until(blocking.entered.is_set)
                await pilot.pause()

        run(body())
        for thread in threading.enumerate():
            if thread.name.startswith("ish-"):
                assert thread.daemon, thread.name

    def test_closing_does_not_wait_for_the_index(self) -> None:
        blocking = self.Blocking()
        app = IshApp(blocking, Path("."), limit=5, debounce_ms=10)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _until(blocking.entered.is_set)
                await pilot.pause()

        started = time.monotonic()
        run(body())
        assert time.monotonic() - started < 5.0

    def test_the_index_thread_stops_talking_once_closed(self) -> None:
        """A thread must not touch the interface after it has gone."""
        blocking = self.Blocking()
        app = IshApp(blocking, Path("."), limit=5, debounce_ms=10)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _until(blocking.entered.is_set)
                await pilot.pause()

        run(body())
        assert app._leaving.is_set()
        assert not app._still_here()

    def test_a_search_that_ends_after_the_widgets_went_draws_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hold a search until the window has removed its widgets."""
        gate = threading.Event()

        class Held(FakeSession):
            def search(self, query: str, limit: int = 5) -> list[Match]:
                found = super().search(query, limit)
                gate.wait(timeout=5)
                return found

        session = Held()
        app = IshApp(session, Path("."), debounce_ms=0)
        remove_widgets = app._close_all

        async def close_all() -> None:
            searches = list(app.workers)
            await remove_widgets()
            assert not app.query("#search-box")
            gate.set()
            await _until(lambda: all(search.is_finished for search in searches))

        monkeypatch.setattr(app, "_close_all", close_all)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("a")
                await _until(lambda: session.queries)

        run(body())
        assert gate.is_set()

    def test_quit_is_bound_to_the_usual_keys(self) -> None:
        keys = {
            binding.key if isinstance(binding, Binding) else binding[0]
            for binding in IshApp.BINDINGS
        }
        assert {"escape", "ctrl+c", "ctrl+q"} <= keys


class TestTypingBeforeTheIndexOpens:
    """Verify the query field is useful from the first frame.

    Opening an index of a large tree takes most of a second, and a field
    that cannot be typed into reads as an interface that has not started.
    """

    class Slow:
        """A use case whose index takes a while to open."""

        def also_searched(self, query):
            return None

        def encodings_of(self, path: Path, chunk: Chunk | None = None):
            return self.settings.encodings

        refresh_waits = False

        def hang_up(self) -> None:
            """Hold no call of a daemon."""

        def __init__(self, delay: float = 0.4) -> None:
            self.delay = delay
            self.filled = False
            # The index waits for this, or for `delay`, so a test can hold
            # it closed until it has typed and looked.
            self.release = threading.Event()
            self.settings = Settings()
            self.files = Files()
            self.queries: list[str] = []
            self._chunks = [chunk("alpha"), chunk("beta", line=5)]

        def credit_of(self, path):
            return ""

        def page_of(self, chunk):
            return ""

        def kind_of(self, chunk):
            return "code"

        def refresh_pending(self):
            return nullcontext()

        def refresh(self, on_progress=None):
            if on_progress is not None:
                on_progress(Progress(EMBED, done=1, total=2))
            self.release.wait(timeout=self.delay)
            self.filled = True
            return len(self._chunks)

        def reach(self):
            return Reach()

        def filters_of(self, query=""):
            return Filters()

        def chunks(self, query=""):
            return self._chunks if self.filled else []

        def search(self, query, limit=5):
            self.queries.append(query)
            return [Match(c, 0.9) for c in self._chunks if query in (c.symbol or "")]

        def warm(self) -> None:
            return None

        def close(self) -> None:
            return None

    def test_the_field_takes_typing_at_once(self) -> None:
        app = IshApp(self.Slow(), Path("."), limit=5)

        async def body() -> None:
            async with app.run_test():
                # A typed word starts a search worker. Let it end before
                # the screen closes, so it never draws on a closed screen.
                await _idle(app)
                field = app.query_one(Input)
                assert field.disabled is False
                assert field.has_focus

        run(body())

    def test_a_query_typed_while_opening_is_answered(self) -> None:
        """What was typed must not be lost to the wait.

        Hold the index closed until every keystroke has landed, so the
        assertion does not race the opening.
        """
        slow = self.Slow(delay=30)
        app = IshApp(slow, Path("."), limit=5, debounce_ms=10)

        async def body() -> None:
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.press(*"alpha")
                assert app._index_ready is False
                assert slow.queries == []
                slow.release.set()
                for _ in range(300):
                    await asyncio.sleep(0.02)
                    if app._current_results:
                        break
                await pilot.pause()

        run(body())
        assert slow.queries == ["alpha"]
        assert [c.symbol for c, _ in app._current_results] == ["alpha"]

    def test_nothing_is_searched_before_the_index_opens(self) -> None:
        slow = self.Slow(delay=30)
        app = IshApp(slow, Path("."), limit=5, debounce_ms=10)

        async def body() -> None:
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.press(*"alpha")
                # The search worker has waited out the debounce and ended.
                await _idle(app)
                assert app._index_ready is False
                assert slow.queries == []

        run(body())
        slow.release.set()

    def test_the_progress_message_survives_typing(self) -> None:
        """Typing must not wipe the only sign that work is going on."""
        slow = self.Slow(delay=30)
        app = IshApp(slow, Path("."), limit=5, debounce_ms=10)

        async def body() -> None:
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.press(*"alpha")
                await _idle(app)
                assert "Embedded 1 of 2 chunks" in preview_text(app)

        run(body())
        slow.release.set()

    def test_an_empty_field_lists_the_index_when_it_opens(self) -> None:
        app = IshApp(self.Slow(), Path("."), limit=5)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await _until(lambda: len(app._current_results) == 2)

        run(body())


class TestAMessageAfterTheWindowClosed:
    """A highlight of the list raised NoMatches when the window had closed.

    A window that closes removes its widgets, and still handles the
    messages on their way. Each one that draws in the preview pane then
    found no pane.
    """

    @staticmethod
    async def _closed(app: IshApp, pilot) -> None:
        """Open the index, then take the pane away as a closing window does."""
        await _ready(app, pilot)
        await pilot.pause()
        await app.query_one("#preview-pane", Static).remove()

    def test_a_highlight_of_the_list_draws_nothing(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await self._closed(app, pilot)
                app.query_one(OptionList).highlighted = 1
                await pilot.pause()

        run(body())

    def test_a_step_of_the_index_finds_no_status_line(self) -> None:
        """The status line and the key bar go with the window too."""
        app = IshApp(FakeSession(), Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await self._closed(app, pilot)
                await app.query_one(StatusLine).remove()
                await app.query_one("#keys", Static).remove()
                app._show_status("Embedded 1 of 2 chunks")
                app.show_keys()
                assert not app.query(StatusLine)

        run(body())

    def test_a_search_with_no_result_draws_nothing(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await self._closed(app, pilot)
                app._populate_results([], show_scores=False)
                assert app._current_results == []

        run(body())

    def test_the_index_thread_draws_nothing(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await self._closed(app, pilot)
                app._current_results = []
                app._index_ready = app._stored_ready = False
                app._show_status("Embedded 1 of 2 chunks")
                app._on_index_error("no backend")
                app._on_stored_ready([chunk("alpha")])
                app._on_index_ready()
                # Neither took the index as open: nothing shows it.
                assert app._stored_ready is False
                assert app._index_ready is False
                assert app._current_results == []

        run(body())


class TestWorkerErrors:
    """Verify a failure on the search thread reaches the caller."""

    def test_an_exception_is_carried_back(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body() -> None:
            async with app.run_test():

                def explode() -> None:
                    raise RuntimeError("boom")

                with pytest.raises(RuntimeError, match="boom"):
                    await app._off_loop(explode)

        run(body())

    def test_a_result_is_carried_back(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body() -> None:
            async with app.run_test():
                assert await app._off_loop(lambda value: value * 2, 21) == 42

        run(body())

    def test_stale_work_reports_nothing(self) -> None:
        """Both paths return None once a later keystroke has replaced them."""
        app = IshApp(FakeSession(), Path("."))
        app._generation = 2
        assert app._search_if_current(1, "old") is None
        assert app._listing_if_current(1, "") is None


class TestStaleResultsAreNotShown:
    """Verify a reply nobody is waiting for never reaches the screen.

    A later keystroke replaces an earlier search, and the earlier one
    must leave the results as the newer query found them.
    """

    def test_a_stale_search_leaves_the_results_alone(self) -> None:
        app = IshApp(FakeSession(), Path("."), debounce_ms=10)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _idle(app)
                shown = app._current_results
                assert shown

                # Whatever comes back is out of date.
                app._search_if_current = lambda generation, query: None
                await pilot.press(*"bb")
                await _idle(app)
                assert app._current_results is shown

        run(body())

    def test_a_stale_listing_leaves_the_results_alone(self) -> None:
        app = IshApp(FakeSession(), Path("."), debounce_ms=10)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _idle(app)
                shown = app._current_results

                # Deleting a character searches too, so silence both
                # paths and check that neither writes to the screen.
                app._listing_if_current = lambda generation, query: None
                app._search_if_current = lambda generation, query: None
                for _ in range(5):
                    await pilot.press("backspace")
                await _idle(app)
                assert app._current_results is shown

        run(body())


class TestTheme:
    """Verify that the picker draws in the theme the settings name."""

    @pytest.mark.parametrize(
        "theme", ["ansi-dark", "ansi-light", "textual-dark", "solarized-light"]
    )
    def test_the_highlighted_result_stands_out_in_every_theme(self, theme) -> None:
        """Under ansi-dark the highlighted row was drawn as every other row.

        The query field keeps the focus, and an ANSI theme leaves the
        highlight of a list without focus in the colors of the list.
        """
        from textual.widgets import OptionList

        app = IshApp(FakeSession(), Path("."), theme=theme)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                found = app.query_one(OptionList)
                marked = found.get_component_rich_style(
                    "option-list--option-highlighted"
                )
                assert found.highlighted == 0
                assert marked.bgcolor != found.rich_style.bgcolor

        run(body())

    @pytest.mark.parametrize(
        "theme", ["ish-paper", "ish-ink", "ansi-dark", "ansi-light"]
    )
    def test_each_part_of_the_highlighted_result_reads(self, theme) -> None:
        """Issue #361: a part of the highlighted row faded into the highlight.

        Under ansi-dark the bar was green on the white highlight, and in
        every theme the terminal dimmed the kind, the place, and the score
        by a factor of its own. A row that is not highlighted keeps its dim.
        """
        app = IshApp(FakeSession(), Path("."), theme=theme)

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _until(lambda: "━" in row_text(app, 0))
                found = app.query_one(ResultList)
                assert found.highlighted == 0
                assert row_text(app, 0).endswith(" ━━━━━")
                assert unreadable(found, 0) == []
                drawn = drawn_parts(found, 0)
                assert drawn[0][0] == "▌"
                cursor = found.get_component_rich_style(
                    "option-list--option-highlighted"
                )
                if theme.startswith("ansi"):
                    assert {style.color for _, style in drawn} == {cursor.color}
                else:
                    accent = found.get_component_rich_style("result-list--bar")
                    assert drawn[0][1].color == accent.color

        run(body())

    def test_a_row_that_is_not_highlighted_keeps_its_colors(self) -> None:
        app = IshApp(FakeSession(two_files()), Path("."), theme="ish-ink")

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _until(lambda: "━" in row_text(app, 0))
                found = app.query_one(ResultList)
                await _until(lambda: found.option_count == 3)
                quiet = [text for text, style in drawn_parts(found, 1) if style.dim]
                assert "fn " in quiet
                assert "━━━━━" in quiet

        run(body())

    def test_the_track_of_a_score_keeps_its_faint_color(self) -> None:
        """The track holds no text, so the highlighted row keeps its color."""

        def one(name: str, score: float) -> list[Match]:
            return [Match(chunk(name), score)]

        session = FakeSession()
        session.search = lambda query, limit=5: one("alpha", 0.4)  # type: ignore[method-assign]
        app = IshApp(session, Path("."), theme="ish-paper")

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _until(lambda: "━" in row_text(app, 0))
                found = app.query_one(ResultList)
                tracks = [s for _, s in drawn_parts(found, 0) if s.meta.get(NO_TEXT)]
                assert [s.color.get_truecolor().hex for s in tracks] == ["#e6e3dd"]

        run(body())

    def test_the_named_theme_is_taken(self) -> None:
        app = IshApp(FakeSession(), Path("."), theme="solarized-light")

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert app.theme == "solarized-light"

        run(body())

    def test_an_empty_name_keeps_the_default(self) -> None:
        app = IshApp(FakeSession(), Path("."))
        default = IshApp(FakeSession(), Path(".")).theme

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert app.theme == default

        run(body())

    def test_an_unknown_name_is_reported(self) -> None:
        """A picker that ignores a setting without a word looks broken."""
        app = IshApp(FakeSession(), Path("."), theme="no-such-theme")
        default = IshApp(FakeSession(), Path(".")).theme

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert app.theme == default
                said = [n.message for n in app._notifications]
                assert any("no-such-theme" in message for message in said)

        run(body())

    def test_the_preview_follows_a_dark_theme(self) -> None:
        app = IshApp(FakeSession(), Path("."), theme="gruvbox")

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert preview_style(app) is get_style_by_name(DARK_SYNTAX)

        run(body())

    def test_the_preview_follows_a_light_theme(self) -> None:
        """A dark code block under a light theme reads as a broken pane."""
        app = IshApp(FakeSession(), Path("."), theme="solarized-light")

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert preview_style(app) is get_style_by_name(LIGHT_SYNTAX)

        run(body())

    def test_the_key_moves_to_the_next_theme(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                names = sorted(app.available_themes)
                following = names[(names.index(app.theme) + 1) % len(names)]

                await pilot.press("ctrl+t")
                assert app.theme == following
                said = [n.message for n in app._notifications]
                assert any(following in message for message in said)

        run(body())

    def test_the_key_wraps_at_the_last_theme(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                names = sorted(app.available_themes)
                app.theme = names[-1]

                await pilot.press("ctrl+t")
                assert app.theme == names[0]

        run(body())

    def test_the_preview_follows_the_key(self) -> None:
        """The pane holds a theme it was built with, so build it again."""
        app = IshApp(FakeSession(), Path("."), theme="gruvbox")

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert preview_style(app) is get_style_by_name(DARK_SYNTAX)

                names = sorted(app.available_themes)
                # Stand one before a light theme, then step onto it.
                light = "solarized-light"
                app.theme = names[names.index(light) - 1]
                await pilot.press("ctrl+t")

                assert app.theme == light
                assert preview_style(app) is get_style_by_name(LIGHT_SYNTAX)

        run(body())

    def test_the_key_works_with_nothing_to_preview(self) -> None:
        app = IshApp(FakeSession(chunks=[]), Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                names = sorted(app.available_themes)
                following = names[(names.index(app.theme) + 1) % len(names)]

                await pilot.press("ctrl+t")
                assert app.theme == following

        run(body())


class TestNoColor:
    """Verify that NO_COLOR still strips the color a theme adds.

    Textual reads the variable as the app is built and adds a filter
    that every line goes through. A theme and the preview are both new
    surfaces, and both draw through that filter.
    """

    def test_the_variable_makes_the_picker_monochrome(self, monkeypatch) -> None:
        monkeypatch.setenv("NO_COLOR", "1")
        app = IshApp(FakeSession(), Path("."), theme="solarized-light")

        assert app.no_color is True
        assert any(isinstance(f, NoColor | Monochrome) for f in app._filters)

    def test_color_stays_without_the_variable(self, monkeypatch) -> None:
        monkeypatch.delenv("NO_COLOR", raising=False)
        app = IshApp(FakeSession(), Path("."), theme="solarized-light")

        assert app.no_color is False
        assert not any(isinstance(f, NoColor | Monochrome) for f in app._filters)

    def test_the_preview_still_draws(self, monkeypatch) -> None:
        """Monochrome is a filter over the lines, not a reason to stop."""
        monkeypatch.setenv("NO_COLOR", "1")
        app = IshApp(FakeSession(), Path("."), theme="solarized-light")

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                assert preview_style(app) is get_style_by_name(LIGHT_SYNTAX)

        run(body())


class TestTabCompletes:
    """Verify Tab finishes a filter word without leaving the query field.

    The screen binds Tab to moving focus, and a picker whose query
    field lost focus on Tab would stop taking keystrokes. The word is
    finished the way a shell finishes a path, and the choices are named
    when it cannot be finished.
    """

    def _press(self, keys: str):
        app = IshApp(FakeSession(), Path("."))
        said: list[str] = []
        app.notify = lambda message, **_more: said.append(message)  # type: ignore[method-assign]

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                for key in keys.split():
                    await pilot.press(key)
                # A typed word starts a search worker. Let it end before
                # the screen closes, so it never draws on a closed screen.
                await _idle(app)
                field = app.query_one(Input)
                return field.value, field.cursor_position, field.has_focus, said

        return run(body())

    def test_a_key_is_finished_and_the_cursor_follows(self) -> None:
        value, cursor, focused, _said = self._press("t y tab")
        assert value == "type:"
        assert cursor == len("type:")
        assert focused is True, "the query field must keep focus"

    def test_an_ambiguous_word_grows_and_names_the_choices(self) -> None:
        value, _cursor, _focused, said = self._press("t y p e colon c tab")
        assert value == "type:co"
        assert said == ["code  config"]

    def test_a_word_that_fits_nothing_is_left_alone(self) -> None:
        value, _cursor, _focused, said = self._press("a l p h a tab")
        assert value == "alpha"
        assert said == []


class TestPaintBeforeTheScan:
    """Verify a stored index is on screen before the refresh runs.

    Startup was 0.77 s, most of it the staleness scan across every
    index under the path. The stored answers are good for almost every
    query while that runs, so they are listed first and searched first,
    and the refresh replaces them when it lands.
    """

    class Stored:
        """A session whose index already holds chunks, and refreshes slowly."""

        def also_searched(self, query):
            return None

        def encodings_of(self, path: Path, chunk: Chunk | None = None):
            return self.settings.encodings

        refresh_waits = False

        def hang_up(self) -> None:
            """Hold no call of a daemon."""

        def __init__(self, delay: float = 1.5) -> None:
            self.delay = delay
            self.settings = Settings()
            self.files = Files()
            self.queries: list[tuple[str, bool]] = []
            self._held = [chunk("alpha"), chunk("beta", line=5)]
            self._fresh = [*self._held, chunk("gamma", line=9)]
            self.refreshed = threading.Event()
            # The stored read waits for this, so a test can type first.
            self.gate = threading.Event()
            self.gate.set()
            # The refresh waits for this, or for `delay`, so a test can
            # hold it open until it has seen what it needs.
            self.release = threading.Event()

        def credit_of(self, path):
            return ""

        def page_of(self, chunk):
            return ""

        def kind_of(self, chunk):
            return "code"

        def refresh_pending(self):
            return nullcontext()

        def refresh(self, on_progress=None):
            if on_progress is not None:
                on_progress(Progress(EMBED, done=1, total=2))
            self.release.wait(timeout=self.delay)
            self.refreshed.set()
            return len(self._fresh)

        def reach(self):
            return Reach()

        def filters_of(self, query=""):
            return Filters()

        def chunks(self, query=""):
            if not self.refreshed.is_set():
                self.gate.wait(timeout=5)
                return self._held
            return self._fresh

        def search(self, query, limit=5):
            stored = not self.refreshed.is_set()
            self.queries.append((query, stored))
            source = self._held if stored else self._fresh
            return [Match(c, 0.9) for c in source if query in (c.symbol or "")]

        def warm(self) -> None:
            return None

        def close(self) -> None:
            return None

    def test_the_stored_listing_shows_before_the_refresh_ends(self) -> None:
        session = self.Stored()
        app = IshApp(session, Path("."), limit=5)

        async def body():
            async with app.run_test():
                for _ in range(100):
                    await asyncio.sleep(0.02)
                    if app._current_results:
                        break
                assert app._index_ready is False
                assert not session.refreshed.is_set()
                return [c.symbol for c, _ in app._current_results]

        assert run(body()) == ["alpha", "beta"]

    def test_a_query_is_answered_from_the_stored_index(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The refresh stays open until the test has seen the stored answer.

        The debounce stays open until the last key has arrived, so a slow
        key cannot start a search for a prefix.
        """
        session = self.Stored(delay=30)
        app = IshApp(session, Path("."), limit=5, debounce_ms=400)
        debounce = hold_debounce(monkeypatch, app)
        asked = record_searches(app, monkeypatch)

        async def body():
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.press(*"alpha")
                await _until(lambda: asked[-1:] == ["alpha"])
                debounce.gate.set()
                for _ in range(150):
                    await asyncio.sleep(0.02)
                    if session.queries:
                        break
                ready = app._index_ready
                session.release.set()
                assert ready is False
                return list(session.queries)

        assert run(body()) == [("alpha", True)]

    @pytest.mark.parametrize("quits", [False, True], ids=["test", "person"])
    def test_a_refresh_that_lands_as_the_window_closes_draws_nothing(
        self, monkeypatch: pytest.MonkeyPatch, quits: bool
    ) -> None:
        """Land the refresh after the cancel of the workers, before the widgets go.

        The picker asks the typed query again when the refresh lands. The
        debounce of that search ends once the widgets are gone. A test and
        a person leave the window in two ways, and both close it this way.
        """
        session = self.Stored(delay=30)
        app = IshApp(session, Path("."), limit=5)
        debounce = hold_debounce(monkeypatch, app)
        asked = record_searches(app, monkeypatch)
        remove_widgets = app._close_all

        async def close_all() -> None:
            session.release.set()
            await _until(lambda: asked == ["a", "a"])
            searches = list(app.workers)
            await remove_widgets()
            assert not app.query("#filters")
            debounce.gate.set()
            await _until(lambda: all(search.is_finished for search in searches))

        monkeypatch.setattr(app, "_close_all", close_all)

        async def type_a_query(pilot: Pilot) -> None:
            await _until(lambda: app._current_results)
            await pilot.press("a")
            await _until(lambda: asked == ["a"])

        async def quit_as_a_person(pilot: Pilot) -> None:
            await type_a_query(pilot)
            app.exit()

        async def body() -> None:
            if quits:
                await app.run_async(headless=True, auto_pilot=quit_as_a_person)
                return
            async with app.run_test() as pilot:
                await type_a_query(pilot)

        run(body())
        assert app._exception is None
        assert asked == ["a", "a"]
        assert session.queries == []

    def test_a_query_typed_before_the_stored_index_lands_is_answered(self) -> None:
        """The stored read may lose the race with the first keystroke."""
        session = self.Stored()
        session.gate.clear()
        app = IshApp(session, Path("."), limit=5, debounce_ms=50)

        async def body():
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.press(*"alpha")
                # No state shows that a search did not run, so the test
                # waits a bounded time, longer than the debounce.
                await asyncio.sleep(0.2)
                assert session.queries == []
                session.gate.set()
                for _ in range(150):
                    await asyncio.sleep(0.02)
                    if session.queries:
                        break
                return list(session.queries)

        assert run(body()) == [("alpha", True)]

    def test_progress_goes_to_the_status_line_over_a_listing(self) -> None:
        """The pane shows a chunk now, so the message must not cover it."""
        app = IshApp(self.Stored(), Path("."), limit=5)

        async def body():
            async with app.run_test():
                await _until(
                    lambda: app._current_results and "Embedded" in status_text(app)
                )
                return status_text(app), preview_text(app)

        header, pane = run(body())
        assert "Embedded 1 of 2 chunks" in header
        assert "Embedded" not in pane

    def test_the_refresh_replaces_the_stored_listing(self) -> None:
        session = self.Stored(delay=0.3)
        app = IshApp(session, Path("."), limit=5)

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await _until(lambda: len(app._current_results) == 3)
                return [c.symbol for c, _ in app._current_results]

        assert run(body()) == ["alpha", "beta", "gamma"]

    def test_the_refresh_answers_the_query_again(self) -> None:
        """Hold the refresh until the stored answer has landed, then let go."""
        session = self.Stored(delay=10.0)
        app = IshApp(session, Path("."), limit=5, debounce_ms=300)

        async def body():
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.press(*"alpha")
                for _ in range(250):
                    await asyncio.sleep(0.02)
                    if ("alpha", True) in session.queries:
                        break
                session.release.set()
                await _ready(app, pilot)
                for _ in range(250):
                    await asyncio.sleep(0.02)
                    if ("alpha", False) in session.queries:
                        break
                return list(session.queries)

        # A slow machine may search a prefix or two on the way. The
        # whole word is asked of the stored index, then of the fresh one.
        queries = run(body())
        assert ("alpha", True) in queries
        assert queries[-1] == ("alpha", False)
        assert queries.index(("alpha", True)) < queries.index(("alpha", False))


class TestWarmUp:
    """Verify the model is loaded once the index is open and nobody waits."""

    def test_warm_follows_the_index(self) -> None:
        order: list[str] = []

        class Recording(FakeSession):
            def refresh(self, on_progress=None) -> int:
                order.append("refresh")
                return super().refresh(on_progress)

            def warm(self) -> None:
                order.append("warm")

        app = IshApp(Recording(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                for _ in range(100):
                    await asyncio.sleep(0.02)
                    if "warm" in order:
                        break

        run(body())
        assert order == ["refresh", "warm"]

    def test_a_model_that_fails_to_load_leaves_the_index_ready(self) -> None:
        """A failure of the model read as a failed index, after the index was ready."""

        class NoModel(FakeSession):
            def warm(self) -> None:
                raise RuntimeError("no daemon")

        app = IshApp(NoModel(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await _until(
                    lambda: [n.message for n in app._notifications],
                    timeout=10,
                )
                said = [n.message for n in app._notifications]
                assert said == ["Could not load the model: no daemon"]
                assert app._index_ready

        run(body())


class TestASearchThatEndsAsThePickerQuits:
    """A search that ends after the picker closed fills nothing and raises nothing.

    The search runs on a worker. When the picker quit as one ended, the
    worker looked up a result list that was gone and failed on the way
    out, which failed one test in about five full runs.
    """

    def test_filling_the_results_after_the_close_does_nothing(self) -> None:
        from ish.domain.match import Match

        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)

        run(body())
        before = list(app._current_results)
        app._populate_results([Match(chunk("late"), 0.5)], show_scores=True)
        assert app._current_results == before


class TestUpdateNotice:
    """The picker names a newer ish once, asked on a thread at the start."""

    def test_a_newer_ish_is_named(self) -> None:
        from ish.interfaces.updates import Update

        found = Update("0.17.0", "0.18.0", ("pipx", "upgrade", "x"))
        app = IshApp(FakeSession(), Path("."), find_update=lambda: found)

        async def body():
            async with app.run_test() as pilot:
                for _ in range(100):
                    await pilot.pause(0.02)
                    if app._notifications:
                        break
                return [n.message for n in app._notifications]

        assert run(body()) == ["ish 0.18.0 is out, and this is 0.17.0. Run: ish update"]

    def test_no_update_and_no_finder_name_nothing(self) -> None:
        for app in (
            IshApp(FakeSession(), Path("."), find_update=lambda: None),
            IshApp(FakeSession(), Path(".")),
        ):

            async def body(app=app):
                async with app.run_test() as pilot:
                    await pilot.pause(0.1)
                    return list(app._notifications)

            assert run(body()) == []

    def test_a_picker_that_closed_is_not_told(self) -> None:
        app = IshApp(FakeSession(), Path("."), find_update=lambda: None)
        app._find_update = None
        app._look_for_update()


class TestATreeWithNoIndex:
    """The picker builds no index, and says how to make one."""

    def test_the_box_of_the_results_alone_shows_the_shared_text(self) -> None:
        from ish.application.freshness import no_index

        session = FakeSession(chunks=[])
        session.missing = no_index(Path("/tree"))
        app = IshApp(session, Path("."))
        text = f"{session.missing}\n\nctrl+y copies the command."

        async def body():
            async with app.run_test() as pilot:
                await _until(lambda: "no index" in status_text(app))
                await pilot.pause()
                assert empty_text(app) == text
                assert preview_text(app) == ""
                assert app._index_ready is False

        run(body())


class TestATreeBesideAnIndexedPlace:
    """The picker lists the sources beside a tree with no index, and says so."""

    def test_the_listing_shows_with_the_shared_text(self) -> None:
        from ish.application.freshness import no_index

        session = FakeSession()
        session.missing = no_index(Path("/tree"))
        session.beside = True
        app = IshApp(session, Path("."))
        said: list[str] = []
        app.notify = lambda message, **kw: said.append(message)  # type: ignore[method-assign]

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await _until(lambda: said == [session.missing])
                assert app._index_ready is True

        run(body())


class TestTheIndexOfANewerIsh:
    """The picker lists the other indexes, and names the one that it leaves out."""

    def test_the_listing_shows_with_one_notice(self) -> None:
        text = "A newer ish wrote the index of /tree/[a]. Update ish to read it."

        class Older(FakeSession):
            def reach(self) -> Reach:
                return Reach(unread=text)

        app = IshApp(Older(), Path("."))
        said: list[tuple[str, dict]] = []
        app.notify = lambda message, **kw: said.append((message, kw))  # type: ignore[method-assign]

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await _until(lambda: bool(said))
                assert app._index_ready is True

        run(body())
        # The path holds brackets, which are no markup of a style.
        assert said == [(text, {"severity": "warning", "markup": False})]

    def test_an_index_that_ish_must_not_write_still_lists(self) -> None:
        """The preview said "Error building index", and no result showed."""
        text = "A newer ish divided the files of /tree/[a]."

        class Left(FakeSession):
            def reach(self) -> Reach:
                return Reach(left=text)

        app = IshApp(Left(), Path("."))
        said: list[tuple[str, dict]] = []
        app.notify = lambda message, **kw: said.append((message, kw))  # type: ignore[method-assign]

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await _until(lambda: bool(said))
                assert app._index_ready is True
                assert app._current_results
                assert "left as it is" in str(app._state)

        run(body())
        assert said == [(text, {"severity": "warning", "markup": False})]


def screen_line(widget, y: int) -> str:
    """Read line *y* of *widget* as the terminal shows it."""
    return "".join(segment.text for segment in widget.render_line(y))


class TestTheLayoutFollowsTheWidth:
    """At 80 columns the results stand above the preview, and wide beside it."""

    def test_80_columns_stack_the_panes(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                results = app.query_one(ResultList).region
                preview = app.query_one("#preview-pane").region
                assert results.x == preview.x
                assert results.bottom <= preview.y
                assert results.width == preview.width == 80
                assert not app.query_one("#main").has_class("wide")

        run(body())

    def test_120_columns_stand_the_panes_side_by_side(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(120, 32)) as pilot:
                await _ready(app, pilot)
                results = app.query_one(ResultList).region
                preview = app.query_one("#preview-pane").region
                assert results.y == preview.y
                assert results.right <= preview.x
                assert app.query_one("#main").has_class("wide")

        run(body())

    def test_a_resize_lays_the_panes_out_again(self) -> None:
        app = IshApp(FakeSession(two_files()), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                assert None not in app._rows
                await pilot.resize_terminal(130, 32)
                await _until(lambda: app.query_one("#main").has_class("wide"))
                # A wide list groups by file, so a heading leads it.
                assert app._rows[0] is None
                await pilot.resize_terminal(80, 24)
                await _until(lambda: not app.query_one("#main").has_class("wide"))
                assert None not in app._rows

        run(body())

    def test_each_box_has_its_title(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                assert app.query_one("#search-box").border_title == "Search"
                assert app.query_one(ResultList).border_title == "Results"
                pane = app.query_one("#preview-pane")
                assert pane.border_title == "src/mod.py:1-2"
                assert pane.border_subtitle == "fn alpha"

        run(body())


class TestAResultLineAt80Columns:
    """One line for each result: kind, name, place, and score, cut with …."""

    def test_a_line_fits_and_shows_each_part(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _until(lambda: app._scored)
                results = app.query_one(ResultList)
                width = results.scrollable_content_region.width
                line = screen_line(results, 0)
                assert len(line) == width
                assert line.startswith("▌fn  alpha  src/mod.py:1")
                assert line.endswith("━━━━━")

        run(body())

    def test_a_long_line_ends_in_an_ellipsis(self) -> None:
        deep = replace(
            chunk("alpha"),
            path=Path("src/" + "/".join(["a_rather_long_folder"] * 4) + "/mod.py"),
        )
        app = IshApp(FakeSession([deep]), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _until(lambda: app._scored)
                results = app.query_one(ResultList)
                line = screen_line(results, 0)
                assert len(line) == results.scrollable_content_region.width
                # The path is cut from the left, so the name and line stay.
                shown = line.removesuffix("━━━━━").rstrip()
                assert shown.startswith("▌fn  alpha  …/")
                assert shown.endswith("/a_rather_long_folder/mod.py:1")

        run(body())

    def test_only_the_highlighted_row_has_the_bar(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                results = app.query_one(ResultList)
                assert screen_line(results, 0).startswith("▌")
                assert screen_line(results, 1).startswith(" ")
                await pilot.press("down")
                await pilot.pause()
                assert screen_line(results, 0).startswith(" ")
                assert screen_line(results, 1).startswith("▌")

        run(body())

    def test_a_search_names_its_count_and_time(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press(*"alpha")
                await _until(lambda: app._scored)
                return count_of(app)

        assert re.fullmatch(r"1 result · \d+ ms", run(body()))


class TestGroupedOrFlat:
    """ctrl+g groups the results by file, or lists them flat."""

    def test_the_key_groups_and_flattens(self) -> None:
        app = IshApp(FakeSession(two_files()), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                keys = app.query_one("#keys", Static)
                results = app.query_one(ResultList)
                assert app._rows == [0, 1, 2]
                assert "^g group" in str(keys.content)
                assert results.border_subtitle == "^g group by file"
                await pilot.press("ctrl+g")
                # A heading, two results of mod.py, a space, a heading,
                # and the result of other.py.
                assert app._rows == [None, 0, 2, None, None, 1]
                assert "^g flat" in str(keys.content)
                assert results.border_subtitle == "^g flat list"
                assert row_text(app, 0).startswith("src/mod.py")
                await pilot.press("ctrl+g")
                assert app._rows == [0, 1, 2]

        run(body())

    def test_the_highlighted_result_stays_through_the_key(self) -> None:
        app = IshApp(FakeSession(two_files()), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("down")
                await pilot.press("ctrl+g")
                return app._highlighted_result()

        assert run(body()) == 1

    def test_moving_steps_over_the_headings(self) -> None:
        app = IshApp(FakeSession(two_files()), Path("."))

        async def body():
            async with app.run_test(size=(120, 32)) as pilot:
                await _ready(app, pilot)
                seen = [app._highlighted_result()]
                for _ in range(3):
                    await pilot.press("down")
                    seen.append(app._highlighted_result())
                return seen

        # The order of the screen: mod.py holds 0 and 2, other.py holds 1.
        assert run(body()) == [0, 2, 1, 1]

    def test_enter_chooses_the_result_of_the_row(self) -> None:
        app = IshApp(FakeSession(two_files()), Path("."))

        async def body():
            async with app.run_test(size=(120, 32)) as pilot:
                await _ready(app, pilot)
                await pilot.press("down", "down", "enter")

        run(body())
        assert app.return_value is not None
        assert app.return_value.chunk.symbol == "alpha_two"

    def test_the_key_with_nothing_listed_is_safe(self) -> None:
        app = IshApp(FakeSession(chunks=[]), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+g")
                return app._rows

        assert run(body()) == []

    def test_a_heading_chooses_nothing(self) -> None:
        app = IshApp(FakeSession(two_files()), Path("."))

        async def body():
            async with app.run_test(size=(120, 32)) as pilot:
                await _ready(app, pilot)
                app._choose(app._result_at(0))
                assert app._result_at(99) is None
                assert app._result_at(None) is None

        run(body())
        assert app.return_value is None


class TestThePreviewKey:
    """ctrl+v hides the preview, so the list takes every row."""

    def test_the_key_hides_and_shows_the_preview(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(140, 24)) as pilot:
                await _ready(app, pilot)
                pane = app.query_one("#preview-pane")
                keys = app.query_one("#keys", Static)
                await pilot.press("alt+p")
                await pilot.pause()
                assert pane.display is False
                assert app.query_one(ResultList).region.height > 12
                assert "alt+p preview" in str(keys.content)
                await pilot.press("alt+p")
                await pilot.pause()
                assert pane.display is True
                assert "alt+p hide preview" in str(keys.content)

        run(body())

    def test_ctrl_v_stays_with_the_query_field(self) -> None:
        """The field cuts and pastes with ctrl+v, as a Windows terminal does."""
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("ctrl+v")
                await pilot.pause()
                assert app.query_one("#preview-pane").display is True

        run(body())


class TestTheKindStyle:
    """tui_kind_style sets the kind column, and tui_kinds a tag of one kind."""

    @pytest.mark.parametrize(
        ("style", "start"),
        [("text", " fn  alpha"), ("nerd", " \uea8c   alpha"), ("none", " alpha")],
    )
    def test_each_style(self, style: str, start: str) -> None:
        settings = Settings(tui_kind_style=style)
        app = IshApp(FakeSession(settings=settings), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                return row_text(app, 0)

        assert run(body()).startswith(start)

    def test_an_override_names_a_kind(self) -> None:
        settings = Settings(tui_kinds=("function=λ",))
        app = IshApp(FakeSession(settings=settings), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                pane = app.query_one("#preview-pane")
                return row_text(app, 0), pane.border_subtitle

        line, subtitle = run(body())
        assert line.startswith(" λ   alpha")
        assert subtitle == "λ alpha"

    def test_a_wrong_override_is_named(self) -> None:
        settings = Settings(tui_kinds=("function",))
        app = IshApp(FakeSession(settings=settings), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                return [n.message for n in app._notifications]

        assert "tui_kinds takes kind=tag, not function" in run(body())


class TestTheStatusLine:
    """The line at the top names the tree, the state of its index, and the place."""

    def test_an_index_up_to_date(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(120, 24)) as pilot:
                await _ready(app, pilot)
                return status_text(app)

        line = run(body())
        assert line.startswith(f"ish  {Path.cwd().name}")
        assert line.endswith("up to date · 2 chunks  ·  this machine")

    def test_a_wide_terminal_names_the_folder_too(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(250, 32)) as pilot:
                await _ready(app, pilot)
                return status_text(app)

        assert short_path(Path.cwd().parent) in run(body())

    def test_a_failed_index(self) -> None:
        app = IshApp(FakeSession(fail="Cannot reach Ollama"), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)):
                await _until(lambda: "index failed" in status_text(app))

        run(body())

    def test_a_tree_with_no_index(self) -> None:
        session = FakeSession()
        session.missing = "No index here."
        app = IshApp(session, Path("."))

        async def body():
            async with app.run_test(size=(80, 24)):
                await _until(lambda: "no index" in status_text(app))

        run(body())

    def test_a_partial_answer(self) -> None:
        session = FakeSession()
        session.missing = "No index here."
        session.beside = True
        app = IshApp(session, Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                return status_text(app)

        assert "partial · 2 chunks" in run(body())

    def test_a_folder_that_the_index_above_leaves_out(self) -> None:
        """The list was empty, and nothing said why."""
        session = FakeSession(chunks=[])
        session.outside = "The index of [/tree] holds nothing of /tree/gen."
        app = IshApp(session, Path("."))

        async def body():
            async with app.run_test(size=(80, 24)):
                await _until(lambda: app._notifications)
                return [n.message for n in app._notifications]

        assert run(body()) == [session.outside]

    def test_the_home_folder_reads_as_a_tilde(self) -> None:
        assert short_path(Path.home()) == "~"
        assert short_path(Path.home() / "src") == "~/src"
        assert short_path(Path("/srv/trees")) == "/srv/trees"


class TestThePreviewMarksTheChunk:
    """The preview shows the chunk in its file, and marks the lines of the chunk."""

    def test_the_lines_of_the_chunk_are_marked(self, tmp_path: Path) -> None:
        source = tmp_path / "a.py"
        source.write_text("".join(f"x{n} = {n}\n" for n in range(1, 21)))
        held = Chunk(source, "", "function", "python", "f", 8, 10)
        app = IshApp(FakeSession(chunks=[held]), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                return preview_content(app)

        shown = run(body())
        assert shown.first == 5
        assert shown.marked == range(8, 11)
        assert shown.lit_lines() == []
        assert "x13 = 13" in shown.code

    def test_an_ansi_theme_marks_the_lines_as_any_other_theme_does(self) -> None:
        app = IshApp(FakeSession(), Path("."), theme="ansi-dark")

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                return preview_content(app)

        shown = run(body())
        assert shown.marked
        assert shown.lit_lines() == []


class TestTheThemesOfIsh:
    """ish-paper and ish-ink are registered beside the themes of Textual."""

    def test_both_are_registered(self) -> None:
        app = IshApp(FakeSession(), Path("."))
        assert {"ish-paper", "ish-ink"} <= set(app.available_themes)

    @pytest.mark.parametrize("theme", ["ish-paper", "ish-ink"])
    def test_the_preview_reads_source_in_the_colors_of_the_theme(self, theme) -> None:
        app = IshApp(FakeSession(), Path("."), theme=theme)

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                return app.theme, preview_style(app)

        name, style = run(body())
        assert name == theme
        assert style is {"ish-paper": PaperStyle, "ish-ink": InkStyle}[theme]


class TestTheThemeIsKeptAtTheEnd:
    """The picker writes the theme the person chose once, as it ends."""

    @staticmethod
    def _writes(monkeypatch) -> list[tuple[str, object]]:
        from ish import config_file

        written: list[tuple[str, object]] = []
        write = config_file.write

        def recording(path, name, value):
            written.append((name, value))
            return write(path, name, value)

        monkeypatch.setattr(config_file, "write", recording)
        return written

    @staticmethod
    def _step_and_quit(app: IshApp, steps: int = 1):
        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                for _ in range(steps):
                    await pilot.press("ctrl+t")
                chosen = app.theme
                said = [n.message for n in app._notifications]
                await pilot.press("escape")
                return chosen, said

        return run(body())

    def test_many_steps_write_once(self, tmp_path: Path, monkeypatch) -> None:
        written = self._writes(monkeypatch)
        app = IshApp(FakeSession(), tmp_path, theme="ish-ink")
        chosen, _said = self._step_and_quit(app, steps=3)
        assert written == [("tui_theme", chosen)]
        assert user_config_path().read_text() == f'tui_theme = "{chosen}"\n'

    @pytest.mark.parametrize("wanted", ["ansi-dark", "ansi-light"])
    def test_a_step_back_to_the_colors_of_the_terminal_is_kept(
        self, tmp_path: Path, wanted: str
    ) -> None:
        """ish-ink is the start on a dark terminal, and ctrl+t leads out of it."""
        app = IshApp(FakeSession(), tmp_path, theme="ish-ink")
        names = sorted(app.available_themes)
        steps = (names.index(wanted) - names.index("ish-ink")) % len(names)
        chosen, _said = self._step_and_quit(app, steps=steps)
        assert chosen == wanted

        def never() -> str:
            raise AssertionError("asked the terminal")

        kept = load_settings(start=tmp_path, environ={}).tui_theme
        assert tui_theme(kept, ask=never) == wanted

    def test_nothing_is_written_while_the_picker_runs(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        written = self._writes(monkeypatch)
        app = IshApp(FakeSession(), tmp_path, theme="ish-ink")

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("ctrl+t")
                return list(written)

        assert run(body()) == []

    def test_an_unchanged_theme_is_not_written(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        written = self._writes(monkeypatch)
        app = IshApp(FakeSession(), tmp_path, theme="ish-ink")
        self._step_and_quit(app, steps=0)
        assert written == []

    def test_a_tree_that_sets_the_theme_is_named(self, tmp_path: Path) -> None:
        tree_file = tmp_path / ".ish" / "config.toml"
        tree_file.parent.mkdir()
        tree_file.write_text('tui_theme = "ish-paper"\n')
        app = IshApp(FakeSession(), tmp_path, theme="ish-ink")
        _chosen, said = self._step_and_quit(app, steps=2)
        named = f"{tree_file} sets tui_theme, so the next start takes that theme."
        assert said.count(named) == 1
        assert not user_config_path().exists()

    def test_the_variable_of_the_option_is_named(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("ISH_TUI_THEME", "ish-ink")
        app = IshApp(FakeSession(), tmp_path, theme="ish-ink")
        _chosen, said = self._step_and_quit(app)
        assert (
            "ISH_TUI_THEME sets tui_theme, so the next start takes that theme." in said
        )
        assert not user_config_path().exists()

    def test_a_named_config_file_is_named(self, tmp_path: Path) -> None:
        named = tmp_path / "named.toml"
        named.write_text('tui_theme = "ish-ink"\n')
        app = IshApp(FakeSession(), tmp_path, theme="ish-ink", config=named)
        _chosen, said = self._step_and_quit(app)
        assert f"{named} sets tui_theme, so the next start takes that theme." in said
        assert not user_config_path().exists()

    def test_a_theme_that_cannot_be_kept_reaches_the_caller(
        self, tmp_path: Path
    ) -> None:
        """Textual holds stderr while it runs, so a log line there was lost."""
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text("this is = = not toml\n")
        app = IshApp(FakeSession(), tmp_path, theme="ish-ink")
        chosen, _said = self._step_and_quit(app)
        assert app.theme_failure.startswith(f"Cannot keep the theme {chosen}: ")
        assert user_config_path().read_text() == "this is = = not toml\n"

    def test_a_kept_theme_leaves_no_failure(self, tmp_path: Path) -> None:
        app = IshApp(FakeSession(), tmp_path, theme="ish-ink")
        self._step_and_quit(app)
        assert app.theme_failure == ""


class TestTheHeadingStaysInView:
    """Moving up in a grouped list shows the file of the highlighted row."""

    def test_the_heading_shows_above_the_first_result_of_its_file(self) -> None:
        many = [
            replace(chunk(f"alpha_{n}"), path=Path(f"src/m{n:02}.py"))
            for n in range(20)
        ]
        app = IshApp(FakeSession(many), Path("."))

        async def body():
            async with app.run_test(size=(120, 32)) as pilot:
                await _ready(app, pilot)
                results = app.query_one(ResultList)
                for _ in range(19):
                    await pilot.press("down")
                hidden: list[int] = []
                for _ in range(19):
                    await pilot.press("up")
                    await pilot.pause()
                    row = results.highlighted or 0
                    if results.scroll_offset.y > row - 1:
                        hidden.append(row)
                return hidden

        assert run(body()) == []


class TestATreeOutsideTheWorkingDirectory:
    def test_paths_read_from_the_root_of_the_tree(self, tmp_path: Path) -> None:
        held = replace(chunk("alpha"), path=tmp_path / "pkg" / "mod.py")
        app = IshApp(FakeSession([held]), tmp_path)

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                pane = app.query_one("#preview-pane")
                return row_text(app, 0), pane.border_title

        line, title = run(body())
        assert "  pkg/mod.py:1" in line
        assert title == "pkg/mod.py:1-2"


class TestTheStartPathLoadsNoWriter:
    """The writer of a config file loads tomlkit, which a picker must not pay for."""

    def test_the_picker_and_the_chat_import_no_tomlkit(self) -> None:
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys\n"
                "import ish.interfaces.tui.app, ish.interfaces.tui.chat\n"
                "print(*sorted(m for m in sys.modules if m.startswith("
                "('tomlkit', 'ish.config_file'))))",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert done.stdout.strip() == ""


class TestControlCharacters:
    """Textual draws a character as it is, so the picker takes them out first."""

    HOSTILE = "a\x1b[2J\x9bb"

    def test_a_result_its_source_and_the_status_line(self, tmp_path: Path) -> None:
        root = tmp_path / self.HOSTILE
        root.mkdir()
        found = replace(chunk(self.HOSTILE), path=root / f"{self.HOSTILE}.py")
        session = FakeSession([found])

        async def body():
            app = IshApp(session, root)
            async with app.run_test(size=(140, 40)) as pilot:
                await _ready(app, pilot)
                await _until(lambda: "pass" in preview_text(app))
                pane = app.query_one("#preview-pane", Static)
                title = pane.border_title
                shown = [row_text(app, 0), status_text(app), preview_text(app), title]
                app._show_filters(self.HOSTILE)
                shown.append(str(app.query_one("#filters", Static).content))
                app._say(self.HOSTILE)
                return [*shown, preview_text(app)]

        shown = run(body())
        assert all("a[2Jb" in text for text in shown)
        assert not [text for text in shown if "\x1b" in text or "\x9b" in text]


class OpenEditor:
    """Stand in for the editor, and record the words it ran."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, words, **_kw) -> subprocess.CompletedProcess:
        self.calls.append(words)
        return subprocess.CompletedProcess(words, 0)


async def _opened(app: IshApp) -> None:
    """Wait until each Open of the picker ended."""
    await app.workers.wait_for_complete([w for w in app.workers if w.group == "open"])


class OpeningSession(FakeSession):
    """A fake session that opens a chunk as the real session does."""

    def opening(self, chunk: Chunk, sent: str | None = None):
        from ish.interfaces.python.api import Ish

        return Ish.opening(self, chunk, sent)  # type: ignore[arg-type]


class TestEnterOpensInThisTerminal:
    """Enter opens the highlighted result in the terminal of the picker."""

    def test_enter_gives_the_terminal_to_the_editor_at_the_line(self) -> None:
        editor = OpenEditor()
        events: list[str] = []

        class Leave:
            def __enter__(self) -> None:
                events.append("suspend")

            def __exit__(self, *_exc) -> None:
                events.append("resume")

        app = IshApp(
            OpeningSession(),
            Path("."),
            opens=True,
            environ={"EDITOR": "nvim -R"},
            run=lambda words, **kw: (events.append(" ".join(words)), editor(words))[1],
            leave=Leave,
        )

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("down")
                await pilot.press("enter")
                await _opened(app)
                # The picker is still there, on the row it had.
                assert app.is_running
                assert app.query_one(ResultList).highlighted == 1
                assert app.query_one(Input).value == ""

        run(body())
        assert events == ["suspend", "nvim -R +5 src/mod.py", "resume"]
        assert editor.calls == [["nvim", "-R", "+5", "src/mod.py"]]
        assert app.return_value is None

    def test_the_picker_keeps_its_query_and_its_row_after_the_editor(self) -> None:
        editor = OpenEditor()
        app = IshApp(
            OpeningSession(),
            Path("."),
            opens=True,
            environ={"EDITOR": "vi"},
            run=lambda words, **kw: editor(words),
            leave=nullcontext,
        )

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                field = app.query_one(Input)
                field.value = "bet"
                await _until(lambda: len(app._current_results) == 1)
                await pilot.press("enter")
                await _opened(app)
                assert field.value == "bet"
                assert [m.chunk.symbol for m in app._current_results] == ["beta"]
                assert app.query_one(ResultList).highlighted is not None

        run(body())
        assert editor.calls == [["vi", "+5", "src/mod.py"]]

    def test_a_document_goes_to_the_opener_of_the_system(self, tmp_path) -> None:
        from ish.domain.location import PageRange

        pdf = replace(chunk("spec"), path=tmp_path / "fips.pdf", place=PageRange(4, 5))
        editor = OpenEditor()
        opened: list[tuple] = []
        app = IshApp(
            OpeningSession(chunks=[pdf]),
            Path("."),
            opens=True,
            environ={"VISUAL": "nvim"},
            run=lambda words, **kw: editor(words),
            leave=nullcontext,
            open_default=lambda words, file: opened.append((words, file)),
        )

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("enter")
                await _opened(app)

        run(body())
        assert editor.calls == []
        assert opened == [(["xdg-open", str(pdf.path)], pdf.path)]

    def test_with_no_editor_the_picker_says_what_to_set(self) -> None:
        editor = OpenEditor()
        app = IshApp(
            OpeningSession(),
            Path("."),
            opens=True,
            environ={},
            run=lambda words, **kw: editor(words),
            leave=nullcontext,
        )

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("enter")
                await _opened(app)
                said = [str(n.message) for n in app._notifications]
                assert (
                    "Set $VISUAL, $EDITOR, or the editor setting, to open a source."
                    in said
                )

        run(body())
        assert editor.calls == []

    def test_a_second_enter_of_a_source_that_still_reads_opens_nothing_more(
        self,
    ) -> None:
        editor = OpenEditor()
        gate = threading.Event()
        reading = threading.Event()

        class Slow(OpeningSession):
            def opening(self, chunk, sent=None):
                reading.set()
                gate.wait(5)
                return super().opening(chunk, sent)

        app = IshApp(
            Slow(),
            Path("."),
            opens=True,
            environ={"EDITOR": "vi"},
            run=lambda words, **kw: editor(words),
            leave=nullcontext,
        )

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("enter")
                await _until(reading.is_set)
                await pilot.press("enter")
                await pilot.pause()
                gate.set()
                await _opened(app)

        run(body())
        assert len(editor.calls) == 1

    def test_enter_with_nothing_highlighted_opens_nothing(self) -> None:
        app = IshApp(FakeSession(chunks=[]), Path("."), opens=True)

        async def body():
            async with app.run_test() as pilot:
                await _until(lambda: empty_text(app) == "The index holds no chunk yet.")
                await pilot.press("enter")
                await pilot.pause()
                assert app.is_running

        run(body())


class Resumes:
    """A way to give the terminal away, as ``App.suspend`` does.

    Like Textual, it resumes only when the block ends with no exception.
    """

    def __init__(self) -> None:
        self.events: list[str] = []

    def __call__(self):
        from contextlib import contextmanager

        @contextmanager
        def leave():
            self.events.append("suspend")
            yield
            self.events.append("resume")

        return leave()


class TestAFailedStartGivesTheTerminalBack:
    def test_the_terminal_comes_back_and_the_picker_says_why(self) -> None:
        terminal = Resumes()

        def missing(words, **_kw):
            raise FileNotFoundError(2, "No such file or directory")

        app = IshApp(
            OpeningSession(),
            Path("."),
            opens=True,
            environ={"EDITOR": "nonexistent-ed"},
            run=missing,
            leave=terminal,
        )

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("enter")
                await _opened(app)
                said = [str(n.message) for n in app._notifications]
                assert any(m.startswith("Cannot start nonexistent-ed") for m in said)

        run(body())
        assert terminal.events == ["suspend", "resume"]


class TestKeysTypedInTheEditorAreDropped:
    def test_the_keys_pending_when_the_editor_ends_are_flushed(
        self, monkeypatch
    ) -> None:
        from ish.interfaces.tui import frame

        events: list[str] = []
        monkeypatch.setattr(frame, "discard_typed_keys", lambda: events.append("drop"))
        app = IshApp(
            OpeningSession(),
            Path("."),
            opens=True,
            environ={"EDITOR": "vi"},
            run=lambda words, **kw: events.append("edit"),
            leave=nullcontext,
        )

        async def body():
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await pilot.press("enter")
                await _opened(app)

        run(body())
        assert events == ["edit", "drop"]

    def test_a_terminal_loses_the_keys_that_wait_on_its_input(
        self, monkeypatch
    ) -> None:
        import os
        import pty
        import select

        from ish.interfaces.tui.frame import discard_typed_keys

        master, slave = pty.openpty()
        try:
            with os.fdopen(slave, "r", closefd=False) as stdin:
                monkeypatch.setattr(sys, "stdin", stdin)
                os.write(master, b"\r\r")
                assert select.select([slave], [], [], 5)[0]
                discard_typed_keys()
                assert select.select([slave], [], [], 0.2)[0] == []
        finally:
            os.close(master)
            os.close(slave)

    def test_no_terminal_on_input_is_no_error(self, monkeypatch) -> None:
        import io

        from ish.interfaces.tui.frame import discard_typed_keys

        monkeypatch.setattr(sys, "stdin", io.StringIO())
        discard_typed_keys()

    def test_a_platform_with_no_termios_is_no_error(self, monkeypatch) -> None:
        from ish.interfaces.tui.frame import discard_typed_keys

        monkeypatch.setitem(sys.modules, "termios", None)
        discard_typed_keys()

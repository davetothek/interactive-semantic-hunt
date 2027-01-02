"""Test the way from one tree or side to the next in the picker.

``test_switch.py`` tests the list of the places and the chat. Each test
here runs ``in_turn()`` with a real picker for each place.
"""

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Static
from textual.worker import WorkerFailed

from ish.application.ports.chunk_source import ChunkSourceError
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.interfaces import refresher
from ish.interfaces.places import NO_SERVER, Carried, Opened, Place
from ish.interfaces.python.session import Reach
from ish.interfaces.tui import app as picker
from ish.interfaces.tui.app import AskThis, IshApp
from ish.interfaces.tui.screens import PlacesScreen
from ish.settings import Settings
from tests.unit.interfaces.tui.fakes import (
    FakeSession,
    _idle,
    _until,
    chunk,
    empty_text,
)
from tests.unit.interfaces.tui.test_switch import (
    HOST,
    URL,
    Machine,
    driven,
    field,
    over,
    status,
    told,
)
from tests.unit.interfaces.tui.test_tui_app import preview_text

SENT = "def remote_reset():\n    pass\n"


@pytest.fixture(autouse=True)
def uncapped(monkeypatch) -> None:
    """Load no numpy for a refresh or a search."""
    monkeypatch.setattr(refresher, "cap_blas_threads", lambda: None)
    monkeypatch.setattr(picker, "cap_blas_threads", lambda: None)


class Tree(FakeSession):
    """A tree of this machine, which records its refresh, searches, and close."""

    def __init__(self, path: Path, *names: str) -> None:
        super().__init__([chunk(name, line=n * 9 + 1) for n, name in enumerate(names)])
        self.place = str(path)
        self.done: list[str] = []
        # Set when a refresh may end, and when a search may end.
        self.fresh = threading.Event()
        self.fresh.set()
        self.answer = threading.Event()
        self.answer.set()

    def refresh(self, _on_progress: object = None) -> int:
        self.done.append("refresh")
        assert self.fresh.wait(10)
        self.done.append("refreshed")
        self._pending = False
        return len(self._chunks)

    def held(self) -> int:
        return len(self._chunks)

    def search(self, query: str, limit: int = 5) -> list[Match]:
        self.done.append("search")
        assert self.answer.wait(10)
        assert "closed" not in self.done, "a closed session answers no search"
        found = super().search(query, limit)
        self.done.append("searched")
        return found

    def close(self) -> None:
        self.done.append("closed")


class Far(FakeSession):
    """The server, whose search a test can hold back or fail."""

    def __init__(self) -> None:
        super().__init__([])
        self.place = URL
        self.answer = threading.Event()
        self.answer.set()
        self.refusal: Exception | None = None
        self.sent = SENT
        self.found = chunk("remote_reset", line=40)
        self.requests: list[str] = []
        self.also: str | None = None

    def read(self, tool: str, _arguments: dict) -> str:
        self.requests.append(tool)
        return "{}"

    def also_searched(self, query: str) -> str | None:
        """Return what the test says that a wordbook added."""
        return self.also

    def find(self, query: str, _limit: int) -> list[Match]:
        self.requests.append(query)
        assert self.answer.wait(10)
        if self.refusal is not None:
            raise self.refusal
        return [Match(self.found, 0.9)]

    def filters_of(self, query: str = "") -> Any:
        raise AssertionError("a server knows no filters of this machine")

    def credit_of(self, path: Path) -> str:
        return getattr(self, "credits", {}).get(path, "")

    def page_of(self, chunk: Chunk) -> str:
        return getattr(self, "pages", {}).get(chunk.path, "")

    def text_of(self, _chunk: Chunk) -> str | None:
        return self.sent

    def preview(self, _chunk: Chunk, sent: str | None = None) -> str:
        return self.sent or "The server sent no text of this chunk."


class Pickers(Machine):
    """The places of a picker, and the pickers it showed."""

    def __init__(self, tmp_path: Path, *, remote: str = URL, side: str = "app") -> None:
        super().__init__(tmp_path, remote=remote)
        self.trees: dict[str, Any] = {
            "app": Tree(tmp_path / "app", "alpha", "beta"),
            "docs": Tree(tmp_path / "docs", "alpha_guide", "gamma"),
            "old": Tree(tmp_path / "old", "ancient"),
        }
        self.server: Any = Far()
        first = self.tree(self.trees[side]) if side else Opened(self.server)
        self.places.shown = first
        self.places.tree = first if side else None
        self.places.server = None if side else first

    def chat(self, carried: Carried) -> Any:
        shown = self.places.shown
        host = shown.place.host
        return IshApp(
            shown.session,
            self.root if host is not None else shown.place.path,
            debounce_ms=0,
            asks=True,
            refresher=shown.refresh,
            places=self.places,
            carried=carried,
        )


def names(app: Any) -> list[str]:
    return [str(match.chunk.symbol) for match in app._current_results]


def preview(app: Any) -> str:
    """Return the text of the preview: a source, or a message."""
    shown = app.query_one("#preview-pane", Static).content
    return str(getattr(shown, "code", shown))


def count(app: Any) -> str:
    return str(app.query_one("#search-box").border_subtitle)


async def across(app: Any, pilot: Any) -> None:
    """Go to the other side through the list, as a person does."""
    await pilot.press("ctrl+r")
    await pilot.pause()
    assert isinstance(app.screen, PlacesScreen)
    await pilot.press("ctrl+r")


class TestThePickerOnTheServer:
    """Case 1: the query that is typed searches the server, and back again."""

    def test_the_typed_query_searches_each_side(self, tmp_path) -> None:
        machine = Pickers(tmp_path)

        async def first(app: Any, pilot: Any) -> None:
            await _until(lambda: app._index_ready)
            field(app).value = "alpha"
            await _until(lambda: names(app) == ["alpha"])
            await across(app, pilot)
            await over(app)

        async def second(app: Any, pilot: Any) -> None:
            assert field(app).value == "alpha"
            await _until(lambda: names(app) == ["remote_reset"])
            assert app.query_one(".field").has_class("server")
            assert HOST in status(app)
            assert "secret" not in status(app)
            assert told(app) == []
            await _until(lambda: "remote_reset" in preview(app))
            await across(app, pilot)
            await over(app)

        async def third(app: Any, _pilot: Any) -> None:
            await _until(lambda: names(app) == ["alpha"])
            assert "this machine" in status(app)
            assert not app.query_one(".field").has_class("server")
            app.exit()

        machine.run(first, second, third)
        assert machine.server.requests == ["index_status", "alpha"]
        assert "closed" not in machine.trees["app"].done

    def test_with_no_words_it_says_to_type_and_asks_nothing(self, tmp_path) -> None:
        machine = Pickers(tmp_path, side="")

        async def act(app: Any, _pilot: Any) -> None:
            await _until(lambda: f"Type to search {HOST}" in preview(app))
            field(app).value = "type:doc "
            await _idle(app)
            assert f"Type to search {HOST}" in preview(app)
            assert names(app) == []
            app.exit()

        machine.run(act)
        assert machine.server.requests == []

    def test_a_result_with_no_text_marks_no_line(self, tmp_path) -> None:
        machine = Pickers(tmp_path, side="")
        machine.server.sent = ""
        machine.server.found = Chunk(
            path=Path("a.md"),
            text="",
            kind="section",
            language="markdown",
            symbol="A",
            start_line=3,
            end_line=9,
        )

        async def act(app: Any, _pilot: Any) -> None:
            field(app).value = "reset"
            await _until(lambda: names(app))
            assert not app._around(machine.server.found).marked
            app.exit()

        machine.run(act)

    def test_a_search_that_waits_says_so_and_keeps_the_window_live(
        self, tmp_path
    ) -> None:
        machine = Pickers(tmp_path, side="")
        machine.server.answer.clear()

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "reset"
            await _until(lambda: count(app) == f"searching {HOST}…")
            await pilot.press("x")
            assert field(app).value.count("x") == 1
            machine.server.answer.set()
            await _until(lambda: names(app) == ["remote_reset"])
            assert "searching" not in count(app)
            app.exit()

        machine.run(act)

    def test_a_search_that_fails_says_why_and_the_next_one_works(
        self, tmp_path
    ) -> None:
        """Case 4: a login that ends later names the command to sign in."""
        machine = Pickers(tmp_path, side="")
        machine.server.refusal = ChunkSourceError(
            f"{HOST} refused your login. [bold]Run: ish remote login\x1b[31m"
        )

        async def act(app: Any, _pilot: Any) -> None:
            field(app).value = "reset"
            await _until(lambda: told(app))
            assert "[bold]Run: ish remote login" in told(app)[-1]
            assert "\x1b" not in told(app)[-1]
            assert count(app) == ""
            machine.server.refusal = None
            field(app).value = "reset again"
            await _until(lambda: names(app) == ["remote_reset"])
            app.exit()

        machine.run(act)

    def test_a_failure_of_a_local_search_is_not_a_notice(self, tmp_path) -> None:
        """A broken index ends the picker with its error. No reply hides it."""
        machine = Pickers(tmp_path)

        def broken(*_args: object, **_kwargs: object) -> list[Match]:
            raise OSError("the index is damaged")

        machine.trees["app"].search = broken

        async def act() -> None:
            app = machine.chat(Carried(text="alpha"))
            async with app.run_test():
                await _until(lambda: app._exit)

        with pytest.raises(WorkerFailed, match="the index is damaged"):
            asyncio.run(act())

    def test_a_value_error_of_a_local_search_is_no_half_typed_filter(
        self, tmp_path
    ) -> None:
        """An index of another model raises one, and the picker showed nothing."""
        machine = Pickers(tmp_path)

        def broken(*_args: object, **_kwargs: object) -> list[Match]:
            raise ValueError("the index holds 384-dimension vectors")

        machine.trees["app"].search = broken

        async def act() -> None:
            app = machine.chat(Carried(text="alpha"))
            async with app.run_test():
                await _until(lambda: app._exit)

        with pytest.raises(WorkerFailed, match="384-dimension"):
            asyncio.run(act())

    def test_a_half_typed_filter_asks_the_server_nothing(self, tmp_path) -> None:
        """The server refused the value, and a notice showed on each letter after."""
        machine = Pickers(tmp_path, side="")

        async def act(app: Any, _pilot: Any) -> None:
            field(app).value = "reset"
            await _until(lambda: names(app) == ["remote_reset"])
            asked = list(machine.server.requests)
            field(app).value = "reset under:/*"
            await _until(
                lambda: "under: /*" in str(app.query_one("#filters", Static).content)
            )
            await _idle(app)
            assert machine.server.requests == asked
            assert names(app) == ["remote_reset"]
            assert (told(app), count(app)) == ([], "")
            app.exit()

        machine.run(act)

    def test_a_filter_that_does_not_parse_says_nothing(self, tmp_path) -> None:
        machine = Pickers(tmp_path, side="")
        machine.server.refusal = ValueError("half a filter")

        async def act(app: Any, _pilot: Any) -> None:
            field(app).value = "reset"
            await _until(lambda: "reset" in machine.server.requests)
            await _idle(app)
            assert (told(app), count(app)) == ([], "")
            app.exit()

        machine.run(act)

    def test_tab_finishes_a_filter_from_the_open_tree(self, tmp_path) -> None:
        machine = Pickers(tmp_path)

        async def first(app: Any, pilot: Any) -> None:
            await across(app, pilot)
            await over(app)

        async def second(app: Any, pilot: Any) -> None:
            field(app).value = "lang:pyth"
            field(app).cursor_position = 9
            await pilot.press("tab")
            assert field(app).value.startswith("lang:python")
            app.exit()

        machine.run(first, second)

    def test_tab_does_nothing_with_no_open_tree(self, tmp_path) -> None:
        machine = Pickers(tmp_path, side="")

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "lang:pyth"
            await pilot.press("tab")
            assert field(app).value == "lang:pyth"
            app.exit()

        machine.run(act)

    def test_the_picker_ends_with_a_result_of_the_server(self, tmp_path) -> None:
        machine = Pickers(tmp_path, side="")

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "reset"
            await _until(lambda: names(app))
            await pilot.press("enter")

        chosen, _score = machine.run(act)
        assert chosen == machine.server.found

    def test_a_question_goes_on_in_the_chat(self, tmp_path) -> None:
        machine = Pickers(tmp_path, side="")

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "what resets it?"
            await pilot.press("ctrl+l")

        assert machine.run(act) == AskThis("what resets it?")


class TestThePickerOnAnotherTree:
    """Case 2: the query and the layout go along, and the old tree closes last."""

    def test_the_query_the_group_and_the_preview_go_along(self, tmp_path) -> None:
        machine = Pickers(tmp_path)

        async def first(app: Any, pilot: Any) -> None:
            await _until(lambda: app._index_ready)
            field(app).value = "alpha"
            app.theme = "ish-paper"
            await pilot.press("ctrl+g")
            app._preview_shown = False
            app.go(machine.path("docs"))
            await over(app)

        async def second(app: Any, _pilot: Any) -> None:
            await _until(lambda: names(app) == ["alpha_guide"])
            assert app.theme == "ish-paper"
            assert app.grouped is True
            assert app.query_one("#preview-pane").has_class("hidden")
            assert "docs" in status(app)
            app.exit()

        machine.run(first, second)

    def test_the_old_tree_closes_after_its_refresh_and_its_search(
        self, tmp_path
    ) -> None:
        machine = Pickers(tmp_path)
        old = machine.trees["app"]

        async def first(app: Any, _pilot: Any) -> None:
            await _until(lambda: app._index_ready)
            old.answer.clear()
            field(app).value = "alpha"
            await _until(lambda: "search" in old.done)
            app.go(machine.path("docs"))
            await over(app)

        async def second(app: Any, _pilot: Any) -> None:
            await _until(lambda: names(app) == ["alpha_guide"])
            assert "closed" not in old.done
            old.answer.set()
            await _until(lambda: "closed" in old.done)
            assert names(app) == ["alpha_guide"]
            app.exit()

        machine.run(first, second)
        assert old.done[-2:] == ["searched", "closed"]

    def test_a_late_refresh_of_the_old_tree_draws_nothing(self, tmp_path) -> None:
        machine = Pickers(tmp_path)
        old = machine.trees["app"]
        old.fresh.clear()

        async def first(app: Any, _pilot: Any) -> None:
            await _until(lambda: "refresh" in old.done)
            app.go(machine.path("docs"))
            await over(app)

        async def second(app: Any, pilot: Any) -> None:
            await _until(lambda: names(app) == ["alpha_guide", "gamma"])
            old.fresh.set()
            await _until(lambda: "closed" in old.done)
            await pilot.pause()
            assert names(app) == ["alpha_guide", "gamma"]
            app.exit()

        machine.run(first, second)
        assert old.done == ["refresh", "refreshed", "closed"]

    @pytest.mark.parametrize("query", ["", "alpha"])
    def test_a_tree_with_no_index_opens_and_says_so(self, tmp_path, query) -> None:
        machine = Pickers(tmp_path)
        missing = "docs has no index. Build one with: ish index docs"
        docs = machine.trees["docs"]
        docs.missing, docs._chunks = missing, []

        async def first(app: Any, _pilot: Any) -> None:
            field(app).value = query
            app.go(machine.path("docs"))
            await over(app)

        async def second(app: Any, _pilot: Any) -> None:
            await _until(lambda: missing in told(app))
            assert field(app).value == query
            assert "no index" in status(app)
            assert empty_text(app) == missing
            assert preview_text(app) == ""
            app.exit()

        machine.run(first, second)
        assert docs.reach() == Reach(missing, False)

    def test_a_choice_that_changes_as_the_tree_opens_closes_it(self, tmp_path) -> None:
        """The person stops after the thread opened it, before the loop reads it."""
        machine = Pickers(tmp_path)

        async def act(app: Any, _pilot: Any) -> None:
            opens = app._open_place

            def late(place: Place, choice: int) -> Any:
                opened = opens(place, choice)
                app.call_from_thread(app.settle)
                return opened

            app._open_place = late
            app.go(machine.path("docs"))
            await _until(lambda: "closed" in machine.trees["docs"].done)
            await _idle(app)
            assert not app._exit
            app.exit()

        machine.run(act)
        assert machine.places.place == machine.path("app")


class TestEscInThePicker:
    """Case 5: Esc stops the wait first, and quits next."""

    @pytest.mark.parametrize("keymap", ["standard", "vim"])
    def test_esc_stops_the_wait_and_quits_nothing(self, tmp_path, keymap) -> None:
        machine = Pickers(tmp_path)
        machine.trees["app"].settings = Settings(tui_keymap=keymap)
        machine.gate.clear()

        async def act(app: Any, pilot: Any) -> None:
            if keymap == "vim":
                await pilot.press("escape")
                assert app.modes.normal
            app.go(machine.path("docs"))
            assert "opening docs… · esc stops" in status(app)
            await pilot.press("escape")
            await pilot.pause()
            assert not app._exit
            assert app.opening is None
            machine.gate.set()
            await _idle(app)
            assert not app._exit
            await pilot.press("escape")
            await over(app)

        assert machine.run(act) is None

    def test_a_failed_open_leaves_the_search_in_use(self, tmp_path) -> None:
        machine = Pickers(tmp_path)
        machine.failure = OSError("the disk is gone")

        async def act(app: Any, _pilot: Any) -> None:
            await _until(lambda: app._index_ready)
            app.go(machine.path("docs"))
            await _until(lambda: told(app))
            assert told(app)[-1] == "Cannot open docs: the disk is gone"
            field(app).value = "beta"
            await _until(lambda: names(app) == ["beta"])
            app.exit()

        machine.run(act)


class TestTheKeyOfThePicker:
    @pytest.mark.parametrize("keymap", ["standard", "vim"])
    def test_the_bar_shows_it_at_80_columns(self, tmp_path, keymap) -> None:
        machine = Pickers(tmp_path)
        machine.trees["app"].settings = Settings(tui_keymap=keymap)

        async def act(app: Any, pilot: Any) -> None:
            await pilot.pause()
            for mode in ("insert", "normal"):
                bar = app.query_one("#keys", Static)
                assert "^r tree" in str(bar.content), mode
                assert len(str(bar.content)) <= bar.size.width, mode
                if keymap == "vim":
                    await pilot.press("escape")
                    await pilot.pause()
            app.exit()

        machine.run(act, size=(80, 24))

    def test_with_no_server_it_says_where_to_set_one(self, tmp_path) -> None:
        machine = Pickers(tmp_path, remote="")

        async def act(app: Any, pilot: Any) -> None:
            await across(app, pilot)
            assert told(app) == [NO_SERVER]
            app.exit()

        machine.run(act)

    def test_a_picker_with_one_place_has_no_list(self, tmp_path) -> None:
        app = IshApp(Tree(tmp_path, "alpha"), tmp_path, debounce_ms=0)

        async def act(app: Any, pilot: Any) -> None:
            await pilot.press("ctrl+r")
            assert not isinstance(app.screen, PlacesScreen)
            assert "^r" not in str(app.query_one("#keys", Static).content)
            app.exit()

        driven(app, act, (80, 24))

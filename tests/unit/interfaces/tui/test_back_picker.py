"""Test the picker that comes back after a chat.

``test_back.py`` tests the way on the side of the chat.
"""

from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Static

from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat
from ish.domain.match import Match
from ish.interfaces import refresher
from ish.interfaces.places import NOTHING, Carried, Kept, Listed, Switch
from ish.interfaces.tui import app as picker_module
from ish.interfaces.tui.app import AskThis, IshApp, PickList
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.frame import ResultList
from tests.unit.interfaces.tui.fakes import _ready, _until
from tests.unit.interfaces.tui.test_keys import keys_text
from tests.unit.interfaces.tui.test_switch import Machine, driven, field, over, told
from tests.unit.interfaces.tui.test_switch_picker import Pickers, Tree, names


@pytest.fixture(autouse=True)
def uncapped(monkeypatch) -> None:
    """Load no numpy for a refresh or a search."""
    monkeypatch.setattr(refresher, "cap_blas_threads", lambda: None)
    monkeypatch.setattr(picker_module, "cap_blas_threads", lambda: None)


def marked(app: Any) -> str | None:
    """Return the name of the marked result."""
    at = app._highlighted_result()
    return None if at is None else app._current_results[at].chunk.symbol


def ended(app: Any, act: Any, size: tuple[int, int]) -> Any:
    """Run *app* while *act* drives it, and fail when the window stays open."""

    async def whole(app: Any, pilot: Any) -> None:
        await act(app, pilot)
        await over(app)

    return driven(app, whole, size)


def picker_of(machine: Pickers, act: Any, carried: Carried = NOTHING) -> Any:
    """Run one picker on the place that shows, and return its value."""
    shown = machine.places.shown
    app = IshApp(
        shown.session,
        Path("."),
        debounce_ms=0,
        asks=True,
        places=machine.places,
        refresher=shown.refresh,
        carried=carried,
    )
    return ended(app, act, (100, 30))


class TestThePickerThatComesBack:
    """The list shows at once with its mark, and a search again keeps the mark."""

    def tree(self, tmp_path: Path) -> tuple[Pickers, Tree]:
        machine = Pickers(tmp_path)
        tree = Tree(tmp_path / "app", "reset_a", "reset_b", "reset_c", "other")
        machine.places.shown.session = tree
        machine.places.shown.refresh._refresher.session = tree  # type: ignore[union-attr]
        return machine, tree

    def asked(self, machine: Pickers) -> Carried:
        """Search, mark the second result, and ask about the query."""

        async def act(app: Any, pilot: Any) -> None:
            await _ready(app, pilot)
            field(app).value = "reset"
            await _until(lambda: names(app) == ["reset_a", "reset_b", "reset_c"])
            await pilot.press("down", "ctrl+l")

        value = picker_of(machine, act)
        assert value == AskThis("reset")
        assert len(value.workers) == 2
        return value.carried

    def test_the_question_takes_the_list_along(self, tmp_path) -> None:
        machine, _tree = self.tree(tmp_path)
        carried = self.asked(machine)
        assert carried.text == "reset"
        found = carried.found
        assert found is not None
        assert [m.chunk.symbol for m in found.matches] == [
            "reset_a",
            "reset_b",
            "reset_c",
        ]
        assert found.marked == 1
        assert found.count.startswith("3 results · ")

    def test_the_first_frame_shows_the_list_and_the_mark(self, tmp_path) -> None:
        machine, tree = self.tree(tmp_path)
        carried = self.asked(machine)
        tree.done.clear()
        tree.answer.clear()

        async def act(app: Any, pilot: Any) -> None:
            assert names(app) == ["reset_a", "reset_b", "reset_c"]
            assert marked(app) == "reset_b"
            box = app.query_one("#search-box")
            assert carried.found is not None
            assert str(box.border_subtitle) == carried.found.count
            # The index is here, so the search runs again and keeps the mark.
            await _until(lambda: "search" in tree.done)
            await pilot.press("down")
            tree.answer.set()
            await _until(lambda: "searched" in tree.done)
            await _ready(app, pilot)
            await pilot.pause()
            assert marked(app) == "reset_c"
            # The refresh of the tree ran once, for both windows.
            assert "refresh" not in tree.done
            # Another query marks its first result.
            field(app).value = "reset_"
            await _until(lambda: app._answered == "reset_")
            assert marked(app) == "reset_a"
            app.exit()

        picker_of(machine, act, carried)

    def test_a_marked_result_that_is_gone_leaves_the_first(self, tmp_path) -> None:
        machine, tree = self.tree(tmp_path)
        carried = self.asked(machine)
        tree._chunks = [tree._chunks[0], tree._chunks[2]]

        async def act(app: Any, pilot: Any) -> None:
            await _until(lambda: names(app) == ["reset_a", "reset_c"])
            assert marked(app) == "reset_a"
            app.exit()

        picker_of(machine, act, carried)

    def test_a_search_of_a_server_is_not_sent_again(self, tmp_path) -> None:
        machine = Pickers(tmp_path, side="")
        far = machine.server
        found = Listed((Match(far.found, 0.9),), 0, "1 · 8 ms", "type:code")

        async def act(app: Any, pilot: Any) -> None:
            await pilot.pause()
            assert marked(app) == "remote_reset"
            assert str(app.query_one("#filters", Static).content) == "type:code"
            field(app).value = "reset it"
            await _until(lambda: "reset it" in far.requests)
            field(app).value = "reset"
            await _until(lambda: "reset" in far.requests)
            app.exit()

        picker_of(machine, act, Carried(text="reset", found=found))
        assert far.requests == ["reset it", "reset"]

    def test_a_search_that_found_nothing_says_why_again(self, tmp_path) -> None:
        """The box gives the same reason in the first frame, with no new search."""
        machine, _tree = self.tree(tmp_path)
        said = "No results for walrus with type:doc.\n\nRemove type:doc to search all."

        async def ask(app: Any, pilot: Any) -> None:
            await _ready(app, pilot)
            field(app).value = "walrus type:doc"
            await _until(lambda: str(app.query_one(PickList).said) == said)
            await pilot.press("ctrl+l")

        carried = picker_of(machine, ask).carried
        assert carried.found is not None
        assert carried.found.matches == ()

        async def back(app: Any, pilot: Any) -> None:
            assert str(app.query_one(PickList).said) == said
            assert str(app.query_one("#preview-pane", Static).content) == ""
            assert app.query_one(ResultList).option_count == 0
            app.exit()

        picker_of(machine, back, carried)

    def test_a_listing_of_filters_alone_stays_behind(self, tmp_path) -> None:
        """A listing has no score, so the way back lists again."""
        machine, _tree = self.tree(tmp_path)
        listed: list[Listed | None] = []

        async def act(app: Any, pilot: Any) -> None:
            await _ready(app, pilot)
            await _until(lambda: app._answered == "")
            listed.append(app._listed())
            app.exit()

        picker_of(machine, act)
        assert listed == [None]

    def test_results_of_another_query_stay_behind(self, tmp_path) -> None:
        """The person asks before the search of the new words ends."""
        machine, tree = self.tree(tmp_path)

        async def act(app: Any, pilot: Any) -> None:
            await _ready(app, pilot)
            field(app).value = "reset"
            await _until(lambda: app._answered == "reset")
            tree.answer.clear()
            field(app).value = "reset now"
            await pilot.press("ctrl+l")

        value = picker_of(machine, act)
        tree.answer.set()
        assert value == AskThis("reset now")
        assert value.carried.found is None


LEFT = Kept(StoredChat("a", "app", 1.0, 1.0), Filters(), "haiku")
BACK = "go back to the chat that you left, from a query with no words"


class TestTheWayBackToTheChat:
    """A query with no words goes back to the chat that the person left."""

    @pytest.mark.parametrize("key", ["ctrl+l", "alt+enter"])
    @pytest.mark.parametrize("query", ["", "type:doc "])
    def test_the_key_goes_back(self, tmp_path, key: str, query: str) -> None:
        machine = Pickers(tmp_path)
        machine.places.keep(LEFT)

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = query
            await pilot.press(key)

        value = picker_of(machine, act)
        assert value == AskThis("")
        assert value.carried.text == query

    def test_words_ask_a_new_question(self, tmp_path) -> None:
        machine = Pickers(tmp_path)
        machine.places.keep(LEFT)

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "reset"
            await pilot.press("ctrl+l")

        assert picker_of(machine, act) == AskThis("reset")

    def test_the_bar_and_f1_say_so_after_a_chat_alone(self, tmp_path) -> None:
        machine = Pickers(tmp_path)
        bars: list[tuple[bool, bool]] = []

        def look(app: Any) -> None:
            bar = keys_text(app).split("  ")
            bars.append(("^l chat" in bar, "^l ask" in bar))

        async def act(app: Any, pilot: Any) -> None:
            look(app)
            for text in ("reset", "type:doc", ""):
                field(app).value = text
                await pilot.pause()
                look(app)
            shown = [does for part in app.key_help().values() for _key, does in part]
            assert (BACK in shown) is machine.places.kept.left
            if BACK in shown:
                # It stands right below what the same keys do with words.
                assert shown.index(BACK) == 1
            app.exit()

        picker_of(machine, act)
        assert bars == [(False, True)] * 4
        bars.clear()
        machine.places.keep(LEFT)
        picker_of(machine, act)
        assert bars == [(True, False), (False, True), (True, False), (True, False)]

    def test_a_picker_that_leaves_the_place_keeps_its_chat(self, tmp_path) -> None:
        machine = Pickers(tmp_path)
        machine.places.keep(LEFT)
        first = machine.places.shown

        async def act(app: Any, pilot: Any) -> None:
            app.go(machine.path("docs"))

        value = picker_of(machine, act)
        assert isinstance(value, Switch)
        assert machine.places.shown is first
        assert machine.places.kept == LEFT

    def test_with_no_chat_the_key_asks_for_words(self, tmp_path) -> None:
        async def act(app: Any, pilot: Any) -> None:
            await pilot.press("ctrl+l")
            assert told(app) == [
                "Add words to the query first. ctrl+l, alt+enter asks about them."
            ]
            app.exit()

        assert picker_of(Pickers(tmp_path), act) is None


class TestWhatF2Changes:
    """An option of F2 holds in the next window of the program too."""

    @pytest.mark.parametrize("window", ["picker", "chat"])
    def test_the_next_window_takes_it(self, tmp_path, window: str) -> None:
        options = (("tui_keymap", "vim"), ("tui_kind_style", "word"))
        carried = Carried(options=options)
        tree = Tree(tmp_path)
        app = (
            IshApp(tree, tmp_path, carried=carried)
            if window == "picker"
            else ChatApp(Machine(tmp_path).trees["app"], carried=carried)
        )
        assert app.modes.vim
        assert app.kind_style == "word"
        assert app._options == dict(options)

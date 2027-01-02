"""Verify that each empty screen of the picker and the chat says why, and what helps."""

import asyncio
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Input

from ish.application.answer import Answer
from ish.application.filters import Filters
from ish.application.freshness import no_index
from ish.application.ports.chunk_source import ChunkSourceError
from ish.application.ports.embedder import EmbedderFailed
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.interfaces import completion
from ish.interfaces.conversation import CHAT_HINTS, MORE_ASKS, RETRY_ASKS
from ish.interfaces.python.session import Reach
from ish.interfaces.tui.app import IshApp, PickList
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.frame import ResultList
from ish.interfaces.tui.replies import Turns
from ish.settings import Settings
from tests.unit.interfaces.tui.fakes import (
    FakeSession,
    Session,
    _idle,
    _ready,
    _until,
    ask,
    chunk,
    empty_text,
    lines,
    replies,
)
from tests.unit.interfaces.tui.test_chat import listed
from tests.unit.interfaces.tui.test_chat import typed as send
from tests.unit.interfaces.tui.test_keys import keys_text
from tests.unit.interfaces.tui.test_switch import field, told
from tests.unit.interfaces.tui.test_switch_picker import Pickers, names
from tests.unit.interfaces.tui.test_tui_app import count_of, filters_shown, preview_text

TREE = Path("/fw/docs")
MISSING = no_index(TREE)
DEEP = Path("/fw") / "/".join(["folders"] * 12)


def drawn(app: IshApp) -> list[str]:
    """Return each line of the box of the results as the terminal shows it."""
    box = app.query_one(PickList)
    lines = [box.render_line(y).text.rstrip() for y in range(box.size.height)]
    while lines and not lines[-1]:
        lines.pop()
    return lines


def color_of(app: IshApp, text: str) -> str:
    """Return the color of the part of the box that holds *text*."""
    box = app.query_one(PickList)
    for y in range(box.size.height):
        for segment in box.render_line(y):
            if text in segment.text:
                assert segment.style is not None and segment.style.color is not None
                return segment.style.color.get_truecolor().hex
    raise AssertionError(f"{text!r} is not in the box")


def role(app: IshApp, name: str) -> str:
    """Return the color that the theme gives to the role *name*."""
    from textual.color import Color

    return Color.parse(app.get_css_variables()[name]).rich_color.get_truecolor().hex


async def typed(pilot: Any, text: str) -> None:
    """Type *text* over the query, and wait until the picker answered it."""
    pilot.app.query_one(Input).value = text
    await pilot.pause()
    await _idle(pilot.app)


def play(session: Any, script: Any, *, size: tuple[int, int] = (140, 40)) -> Any:
    """Run *script* on a picker of *session* that shows its listing."""

    async def body() -> Any:
        app = IshApp(session, Path("."), debounce_ms=0, theme="ish-ink")
        async with app.run_test(size=size) as pilot:
            await _ready(app, pilot)
            return await script(app, pilot)

    return asyncio.run(body())


class TestASearchThatFindsNothing:
    def test_the_reason_stands_in_the_box_of_the_results(self) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "zebra")
            assert empty_text(app) == "No results for zebra."
            assert drawn(app) == [" No results for zebra."]
            assert preview_text(app) == ""
            assert color_of(app, "No results") == role(app, "foreground")
            assert count_of(app).startswith("0 results · ")

        play(FakeSession(), script)

    def test_the_next_step_follows_in_the_quiet_color(self) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "zebra type:doc")
            assert drawn(app) == [
                " No results for zebra with type:doc.",
                "",
                " Remove type:doc to search all.",
            ]
            assert color_of(app, "Remove") == role(app, "text-muted")

        play(FakeSession(), script)

    def test_a_filter_with_a_wrong_name_says_which(self) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "alpha lang:zebra")
            assert drawn(app) == [
                " No language has the name zebra.",
                "",
                " Press Tab after lang: to see the names.",
            ]

        play(FakeSession(), script)

    def test_filters_alone_that_pass_nothing_say_so(self) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "type:doc")
            assert empty_text(app) == (
                "Nothing passes type:doc.\n\nRemove type:doc to search all."
            )
            assert count_of(app) == "0 chunks"

        play(FakeSession(), script)

    def test_an_index_with_no_chunk_says_so(self) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await _until(lambda: empty_text(app))
            assert empty_text(app) == "The index holds no chunk yet."
            assert preview_text(app) == ""

        play(FakeSession(chunks=[]), script)

    def test_a_filter_of_the_settings_is_the_reason_and_no_step_removes_it(
        self,
    ) -> None:
        """The query holds no such filter, so a person cannot remove it there."""
        session = FakeSession(filters=Filters(type=("doc",)))

        async def script(app: IshApp, pilot: Any) -> None:
            await _until(lambda: empty_text(app))
            assert empty_text(app) == "Nothing passes type:doc."
            await typed(pilot, "zebra")
            assert empty_text(app) == "No results for zebra with type:doc."

        play(session, script)

    def test_an_index_with_no_chunk_says_so_after_a_query_too(self) -> None:
        """The text blamed the words of the query."""

        async def script(app: IshApp, pilot: Any) -> None:
            for query in ("zebra", "type:doc"):
                await typed(pilot, query)
                assert empty_text(app) == "The index holds no chunk yet."

        play(FakeSession(chunks=[]), script)

    def test_the_step_names_no_filter_of_the_settings(self) -> None:
        session = FakeSession(filters=Filters(under="src/"))

        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "zebra type:doc")
            assert empty_text(app) == (
                "No results for zebra with type:doc under:src/.\n\n"
                "Remove type:doc to search more."
            )

        play(session, script)

    def test_the_next_results_take_the_place_of_the_text(self) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "zebra")
            await typed(pilot, "alpha")
            assert empty_text(app) == ""
            assert "alpha" in drawn(app)[-1]
            assert count_of(app).startswith("1 result · ")

        play(FakeSession(), script)

    def test_a_long_reason_wraps_in_a_narrow_box(self) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, " ".join(["walrus"] * 20))
            lines = drawn(app)
            assert len(lines) > 1
            width = app.query_one(PickList).scrollable_content_region.width
            assert all(len(line) <= width - 1 for line in lines)
            assert "…" not in "".join(lines)

        play(FakeSession(), script, size=(80, 24))

    def test_the_text_takes_no_control_character(self) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "zebra\x1b[31m")
            assert "\x1b" not in empty_text(app)

        play(FakeSession(), script)


class TestALabelThatLeavesOutNothing:
    """The results still showed the files, and nothing said that the name is wrong."""

    @pytest.mark.parametrize("query", ["alpha label:-nope", "label:-nope"])
    def test_the_count_names_it(self, query: str) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, query)
            assert names(app)[0] == "alpha"
            assert count_of(app).endswith(" · No label has the name nope.")
            await typed(pilot, "alpha")
            assert "label" not in count_of(app)

        play(FakeSession(), script)

    def test_an_empty_list_has_its_own_reason(self) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "zebra label:-nope type:doc")
            assert empty_text(app).startswith("No results for zebra with type:doc")
            assert "label" not in count_of(app)

        play(FakeSession(), script)

    def test_the_names_are_read_on_the_search_thread(self) -> None:
        session = Named()

        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "alpha label:nope")
            session.read.clear()
            await typed(pilot, "alpha label:-nope ")

        play(session, script)
        assert session.read == ["label:"]
        assert set(session.on_loop) == {False}


class Named(FakeSession):
    """A tree that records each read of the names of a filter."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.read: list[str] = []
        self.on_loop: list[bool] = []

    def values(self, key: str) -> list[str]:
        self.read.append(key)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self.on_loop.append(False)
        else:
            self.on_loop.append(True)
        return completion.values(key, Settings(), Path("."))


class TestAFilterWordHalfTyped:
    @pytest.mark.parametrize("word", ["type:", "type:co", "lang:pyt"])
    def test_the_results_of_the_query_before_stay(self, word: str) -> None:
        session = FakeSession()

        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "alpha")
            count = count_of(app)
            await typed(pilot, f"alpha {word}")
            assert names(app) == ["alpha"]
            assert count_of(app) == count
            assert session.queries == ["alpha"]

        play(session, script)

    def test_a_listing_stays_too(self) -> None:
        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "type:d")
            assert names(app) == ["alpha", "beta"]
            assert filters_shown(app) == "type: d"
            await typed(pilot, "type:doc")
            assert names(app) == []

        play(FakeSession(), script)

    def test_a_picker_that_shows_nothing_yet_answers_it(self) -> None:
        """A picker that got such a query from the one before showed no text at all."""
        from ish.interfaces.places import Carried

        async def body() -> None:
            app = IshApp(
                FakeSession(),
                Path("."),
                debounce_ms=0,
                carried=Carried(text="alpha type:co"),
            )
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await _idle(app)
                assert empty_text(app).startswith("No type has the name co.")

        asyncio.run(body())

    def test_the_names_are_read_once_and_never_on_the_loop(self) -> None:
        session = Named()

        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "alpha")
            assert session.read == []
            for query in ("under:/s", "under:/sr", "under:/zebra/", "type:d"):
                await typed(pilot, f"alpha {query}")
            assert session.read == ["under:", "type:"]
            assert not any(session.on_loop)

        play(session, script)

    def test_a_label_that_came_later_is_a_known_one(self) -> None:
        """The picker stays open while another process refreshes a source."""
        session = Named()
        labels: list[str] = []
        read = session.values
        session.values = lambda key: [*labels] if key == "label:" else read(key)

        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "alpha")
            labels.append("draft")
            await typed(pilot, "alpha label:clutch")
            assert empty_text(app).startswith("No label has the name clutch.")
            labels.append("clutch")
            await typed(pilot, "alpha label:clutch ")
            assert empty_text(app).startswith("No results for alpha with label:clutch.")

        play(session, script)


class Slow(Named):
    """A tree whose searches each wait until the test lets them end."""

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.begun: list[str] = []
        self.go_on = threading.Event()

    def search(self, query: str, limit: int = 5) -> list[Match]:
        self.begun.append(query)
        assert self.go_on.wait(10)
        return super().search(query, limit)


class TestAFilterWordAfterASearchThatStillRuns:
    """The key ended the search before it, and an older answer stayed for good."""

    def test_the_answer_of_the_words_before_it_shows(self) -> None:
        session = Slow()

        async def script(app: IshApp, pilot: Any) -> None:
            assert names(app) == ["alpha", "beta"]
            app.query_one(Input).value = "alpha"
            await _until(lambda: session.begun == ["alpha"])
            app.query_one(Input).value = "alpha type:"
            await pilot.pause()
            session.go_on.set()
            await _idle(app)
            assert names(app) == ["alpha"]
            assert count_of(app).startswith("1 result · ")

        play(session, script)

    def test_a_server_says_which_words_of_a_wordbook_it_added(
        self, tmp_path: Path
    ) -> None:
        machine = Pickers(tmp_path, side="")
        machine.server.also = "Also searched: seal failure."

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "leak"
            await _until(lambda: names(app) == ["remote_reset"])
            await _idle(app)
            assert count_of(app).endswith(" · Also searched: seal failure.")
            app.exit()

        machine.run(act)

    def test_a_server_shows_it_too_and_its_count(self, tmp_path: Path) -> None:
        """The count said ``searching HOST`` for good."""
        machine = Pickers(tmp_path, side="")

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "first"
            await _until(lambda: names(app) == ["remote_reset"])
            machine.server.found = chunk("remote_boot")
            machine.server.answer.clear()
            field(app).value = "reset"
            await _until(lambda: machine.server.requests[-1] == "reset")
            field(app).value = "reset type:"
            await pilot.pause()
            machine.server.answer.set()
            await _idle(app)
            assert names(app) == ["remote_boot"]
            assert count_of(app).startswith("1 result · ")
            app.exit()

        machine.run(act)

    def test_a_key_that_comes_back_to_the_answer_shows_its_count(
        self, tmp_path: Path
    ) -> None:
        machine = Pickers(tmp_path, side="")

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "reset"
            await _until(lambda: names(app) == ["remote_reset"])
            count = count_of(app)
            machine.server.answer.clear()
            field(app).value = "reset type"
            await _until(lambda: count_of(app).startswith("searching "))
            field(app).value = "reset type:"
            await _until(lambda: count_of(app) == count)
            machine.server.answer.set()
            await _idle(app)
            assert machine.server.requests[-1] == "reset type"
            app.exit()

        machine.run(act)


class TestAFolderWithNoSlashAtItsEnd:
    def test_it_is_searched(self) -> None:
        """The results of every folder stood beside the filter ``under: /src``."""
        session = FakeSession()
        session.values = lambda _key: ["/docs/", "/src/"]  # type: ignore[method-assign]
        there = replace(chunk("alpha_guide"), path=Path("docs/a.py"))
        session._chunks.append(there)

        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "alpha")
            assert names(app) == ["alpha", "alpha_guide"]
            await typed(pilot, "alpha under:/docs")
            assert names(app) == ["alpha_guide"]
            assert session.queries == ["alpha", "alpha"]

        play(session, script)


class TestATreeWithNoIndex:
    def missing(
        self,
        script: Any,
        text: str = MISSING,
        *,
        size: tuple[int, int] = (140, 40),
        **options: Any,
    ) -> Any:
        session = FakeSession(chunks=[])
        session.missing = text

        async def body() -> Any:
            app = IshApp(session, Path("."), debounce_ms=0, **options)
            copies: list[str] = []
            app.copy_to_clipboard = copies.append  # type: ignore[method-assign]
            async with app.run_test(size=size) as pilot:
                await _until(lambda: empty_text(app))
                await script(app, pilot, copies)

        asyncio.run(body())
        return session

    def test_the_text_stands_in_the_box_also_after_a_query(self) -> None:
        async def script(app: IshApp, pilot: Any, _copies: list[str]) -> None:
            text = f"{MISSING}\n\nctrl+y copies the command."
            assert empty_text(app) == text
            await typed(pilot, "alpha")
            assert empty_text(app) == text
            assert names(app) == []

        session = self.missing(script)
        assert session.queries == []

    def test_ctrl_y_copies_the_command(self) -> None:
        async def script(app: IshApp, pilot: Any, copies: list[str]) -> None:
            await pilot.press("ctrl+y")
            await pilot.pause()
            assert copies == [f"ish index {TREE}"]
            assert "Copied the command" in told(app)

        self.missing(script)

    def test_enter_starts_nothing(self) -> None:
        async def script(app: IshApp, pilot: Any, copies: list[str]) -> None:
            await pilot.press("enter")
            await pilot.pause()
            assert app.is_running
            assert copies == []

        self.missing(script, opens=True)

    def test_a_text_with_no_command_offers_no_copy(self) -> None:
        text = no_index(TREE, building=True)

        async def script(app: IshApp, pilot: Any, copies: list[str]) -> None:
            assert empty_text(app) == text
            await pilot.press("ctrl+y")
            await pilot.pause()
            assert copies == []

        self.missing(script, text)

    @staticmethod
    def shows(app: IshApp) -> bool:
        """Return True when the box shows each word of its text."""
        return " ".join(drawn(app)).split() == empty_text(app).split()

    @staticmethod
    def pane(app: IshApp) -> Any:
        return app.query_one("#preview-pane")

    @pytest.mark.parametrize(
        "size", [(140, 40), (120, 10), (80, 24), (80, 12), (40, 14)]
    )
    def test_the_whole_text_shows_in_every_window(self, size: tuple[int, int]) -> None:
        async def script(app: IshApp, pilot: Any, _copies: list[str]) -> None:
            await pilot.resize_terminal(*size)
            await _until(lambda: self.shows(app))
            assert preview_text(app) == ""
            await pilot.press("alt+p")
            await pilot.pause()
            assert not self.pane(app).display
            assert self.shows(app)

        self.missing(script)

    @pytest.mark.parametrize("size", [(140, 40), (120, 12), (80, 24), (40, 20)])
    def test_the_text_of_a_long_path_shows_with_no_notice(
        self, size: tuple[int, int]
    ) -> None:
        async def script(app: IshApp, pilot: Any, _copies: list[str]) -> None:
            await pilot.pause()
            assert "".join(drawn(app)).replace(" ", "") == "".join(
                empty_text(app).split()
            )
            assert told(app) == []

        self.missing(script, no_index(DEEP), size=size)

    @pytest.mark.parametrize("size", [(120, 10), (80, 12), (40, 12)])
    def test_a_notice_names_the_key_when_the_window_cuts_the_text(
        self, size: tuple[int, int]
    ) -> None:
        async def script(app: IshApp, pilot: Any, _copies: list[str]) -> None:
            await _until(lambda: told(app))
            assert told(app) == ["ctrl+y copies the command."]
            assert not self.pane(app).display
            assert not any("ctrl+y" in line for line in drawn(app))

        self.missing(script, no_index(DEEP), size=size)

    def test_a_notice_says_a_cut_text_that_names_no_command(self) -> None:
        text = no_index(DEEP, building=True)

        async def script(app: IshApp, pilot: Any, _copies: list[str]) -> None:
            await _until(lambda: told(app))
            assert told(app) == [text]

        self.missing(script, text, size=(40, 10))

    def test_a_window_that_closed_says_nothing_of_a_cut_text(self) -> None:
        async def script(app: IshApp, pilot: Any, _copies: list[str]) -> None:
            await _until(lambda: told(app))
            app.clear_notifications()
            await app.query_one(PickList).remove()
            app._tell_a_cut_text()
            assert told(app) == []

        self.missing(script, no_index(DEEP), size=(80, 12))

    def test_the_key_bar_offers_the_preview_only_where_it_can_show(self) -> None:
        async def script(app: IshApp, pilot: Any, _copies: list[str]) -> None:
            assert "hide preview" in keys_text(app)
            # The drag of the border changes the panes and no size of the window.
            app.share(70)
            await pilot.resize_terminal(140, 10)
            await _until(lambda: not self.pane(app).display)
            await pilot.pause()
            assert "preview" not in keys_text(app)
            app.share(20)
            assert self.pane(app).display
            assert "hide preview" in keys_text(app)
            app.share(70)
            assert not self.pane(app).display
            assert "preview" not in keys_text(app)

        self.missing(script)

    def test_the_preview_gives_its_place_only_while_the_text_needs_it(self) -> None:
        async def script(app: IshApp, pilot: Any, _copies: list[str]) -> None:
            assert self.pane(app).display
            await pilot.resize_terminal(80, 12)
            await _until(lambda: not self.pane(app).display)
            await pilot.resize_terminal(80, 24)
            await _until(lambda: self.pane(app).display)
            # The smallest list that the keys and the drag of the border give.
            app.share(100)
            await pilot.pause()
            assert not self.pane(app).display
            assert self.shows(app)
            app.share(50)
            await pilot.pause()
            assert self.pane(app).display

        self.missing(script)

    def test_a_list_from_before_stays_and_a_notice_says_the_text(self) -> None:
        """The index went away after the picker listed what it held."""

        class Gone(FakeSession):
            def chunks(self, query: str = "") -> list[Chunk]:
                return self._chunks

        session = Gone()
        session.missing = MISSING

        async def body() -> None:
            app = IshApp(session, Path("."), debounce_ms=0)
            async with app.run_test(size=(80, 12)) as pilot:
                await _until(lambda: MISSING in told(app))
                await pilot.pause()
                assert names(app) == ["alpha", "beta"]
                assert "alpha" in preview_text(app)
                assert self.pane(app).display
                # With no result, the text of the tree takes the whole place.
                await typed(pilot, "zebra")
                assert empty_text(app) == "No results for zebra."
                await pilot.press("ctrl+g")
                await _until(lambda: not self.pane(app).display)
                await typed(pilot, "alpha")
                assert names(app) == ["alpha"]
                assert self.pane(app).display

        asyncio.run(body())

    def test_the_normal_mode_names_its_own_key(self, monkeypatch: Any) -> None:
        async def script(app: IshApp, pilot: Any, copies: list[str]) -> None:
            assert empty_text(app).endswith("ctrl+y copies the command.")
            await pilot.press("escape")
            await pilot.pause()
            assert empty_text(app).endswith("yy copies the command.")
            await pilot.press("y", "y")
            await pilot.pause()
            assert copies == [f"ish index {TREE}"]

        real = FakeSession.__init__

        def vim(self: FakeSession, *args: Any, **kw: Any) -> None:
            real(self, *args, settings=Settings(keymap="vim"), **kw)

        monkeypatch.setattr(FakeSession, "__init__", vim)
        self.missing(script)


class Down(FakeSession):
    """A tree whose embedder does not answer for the query ``alpha``."""

    REASON = "Ollama does not answer at http://127.0.0.1:9. Start it."

    def search(self, query: str, limit: int = 5) -> list[Match]:
        if query == "alpha":
            raise EmbedderFailed(self.REASON)
        return super().search(query, limit)


class TestASearchThatFails:
    def test_an_embedder_that_does_not_answer_keeps_the_picker(self) -> None:
        """The picker ended with a traceback while a person typed."""

        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "beta")
            assert names(app) == ["beta"]
            await typed(pilot, "alpha")
            assert names(app) == []
            assert empty_text(app) == f"The search failed: {Down.REASON}"
            assert color_of(app, "The search failed") == role(app, "error")
            assert preview_text(app) == ""
            assert count_of(app) == ""
            await typed(pilot, "beta")
            assert names(app) == ["beta"]
            assert empty_text(app) == ""

        play(Down(), script)

    def test_a_filter_word_after_it_searches_again(self) -> None:
        """The box shows no answer, so there is none to keep."""
        session = Down()

        async def script(app: IshApp, pilot: Any) -> None:
            await typed(pilot, "alpha")
            assert empty_text(app) == f"The search failed: {Down.REASON}"
            session.REASON = "Still down."  # type: ignore[misc]
            await typed(pilot, "alpha type:")
            assert empty_text(app) == "The search failed: Still down."

        play(session, script)

    def test_a_server_that_fails_clears_the_results_of_the_query_before(
        self, tmp_path: Path
    ) -> None:
        machine = Pickers(tmp_path, side="")

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "reset"
            await _until(lambda: names(app) == ["remote_reset"])
            machine.server.refusal = ChunkSourceError("the index moved")
            field(app).value = "reset again"
            await _until(lambda: empty_text(app))
            assert empty_text(app) == "The search failed: the index moved"
            assert names(app) == []
            app.exit()

        machine.run(act)

    def test_a_server_gives_no_names_of_this_machine(self, tmp_path: Path) -> None:
        """A type of the server is not wrong because this tree has no such type."""
        machine = Pickers(tmp_path, side="")
        machine.server.find = lambda _query, _limit: []

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "reset type:spec"
            await _until(lambda: empty_text(app))
            assert empty_text(app) == (
                "No results for reset with type:spec.\n\n"
                "Remove type:spec to search all."
            )
            app.exit()

        machine.run(act)

    def test_a_filter_key_alone_asks_the_server_nothing(self, tmp_path: Path) -> None:
        machine = Pickers(tmp_path, side="")

        async def act(app: Any, pilot: Any) -> None:
            field(app).value = "reset"
            await _until(lambda: names(app) == ["remote_reset"])
            count = count_of(app)
            asked = list(machine.server.requests)
            before = app._generation
            field(app).value = "reset type:"
            await _until(lambda: app._generation > before)
            await _idle(app)
            assert machine.server.requests == asked
            assert names(app) == ["remote_reset"]
            assert count_of(app) == count
            app.exit()

        machine.run(act)


def test_one_chunk_has_a_noun_of_its_own() -> None:
    async def script(app: IshApp, pilot: Any) -> None:
        assert count_of(app) == "1 chunk"

    play(FakeSession(chunks=[chunk("alpha")]), script)


def hello(app: ChatApp) -> str:
    """Return the text in the middle of an empty chat, or nothing."""
    turns = app.query_one(Turns)
    return str(turns.render()) if not turns.children else ""


def talk(session: Any, script: Any, *, size: tuple[int, int] = (100, 30)) -> None:
    async def body() -> None:
        app = ChatApp(session, theme="ish-ink", tree=TREE)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await script(app, pilot)

    asyncio.run(body())


class TestAnEmptyChat:
    def test_it_says_what_it_reads_and_how_to_go_on(self) -> None:
        async def script(app: ChatApp, pilot: Any) -> None:
            text = f"Ask about {app.place.name}\n\n" + "\n".join(CHAT_HINTS)
            assert hello(app) == text
            turns = app.query_one(Turns)
            style = turns.render().spans[0].style
            assert style == "$text-muted"
            # The text stands in the middle of the box, and no scroll bar shows.
            assert turns.size.height == app.query_one("#messages").size.height
            shown = [
                y for y in range(turns.size.height) if turns.render_line(y).text.strip()
            ]
            assert abs(shown[0] - (turns.size.height - 1 - shown[-1])) <= 1

        talk(Session(), script)

    def test_a_question_takes_its_place_and_a_new_chat_brings_it_back(self) -> None:
        async def script(app: ChatApp, pilot: Any) -> None:
            await ask(app, pilot, "why?", 1)
            assert hello(app) == ""
            turns = app.query_one(Turns)
            assert "Ask about" not in "".join(
                turns.render_line(y).text for y in range(turns.size.height)
            )
            app.action_new_chat()
            await pilot.pause()
            await pilot.pause()
            assert hello(app).startswith("Ask about ")

        talk(Session(), script)

    def test_a_tree_with_no_index_says_so_there(self) -> None:
        session = Session()

        class Behind:
            """A refresh that ends at once, on a tree with no index."""

            def start(self, *, on_ready: Any, **_options: Any) -> None:
                threading.Thread(target=on_ready, args=(Reach(MISSING),)).start()

            def stop(self) -> None:
                pass

        async def body() -> None:
            app = ChatApp(session, refresher=Behind(), tree=TREE)  # type: ignore[arg-type]
            async with app.run_test(size=(100, 30)) as pilot:
                await _until(lambda: MISSING in hello(app))
                assert hello(app) == MISSING
                await pilot.pause()

        asyncio.run(body())


class TestAFailedAnswer:
    def asked(self, failure: Exception, script: Any, **settings: Any) -> None:
        session = Session()
        session.settings = Settings(**settings)
        session.failure = failure

        async def run(app: ChatApp, pilot: Any) -> None:
            await ask(app, pilot, "why?", 1)
            await script(app, pilot)

        talk(session, run)

    def test_it_has_the_error_color_and_ends_with_a_way_on(self) -> None:
        async def script(app: ChatApp, pilot: Any) -> None:
            assert replies(app) == ["The question failed: timeout"]
            block = app.query_one("#messages Markdown MarkdownParagraph")
            color = block.styles.color.rich_color.get_truecolor().hex
            assert color == role(app, "error")
            assert lines(app, ".way-on") == [RETRY_ASKS]
            await ask(app, pilot, "/retry", 1)
            await pilot.pause()
            # The answer takes the place of the failure and of its way on.
            assert "The watchdog resets the board. [1]" in replies(app)[0]
            assert lines(app, ".way-on") == []

        self.asked(RuntimeError("timeout"), script)

    def test_the_next_question_takes_the_way_on_away(self) -> None:
        """/retry asks the question before it, which is then another one."""

        async def script(app: ChatApp, pilot: Any) -> None:
            await ask(app, pilot, "And who feeds the cat?", 2)
            await pilot.pause()
            assert replies(app)[0] == "The question failed: timeout"
            assert lines(app, ".way-on") == []

        self.asked(RuntimeError("timeout"), script)

    def test_after_a_failed_edit_retry_asks_the_edited_question(self) -> None:
        """/retry asked the question before the edit, and replaced its answer."""
        session = Session()

        async def script(app: ChatApp, pilot: Any) -> None:
            await ask(app, pilot, "first question", 1)
            await send(app, pilot, "/edit")
            session.failure = RuntimeError("timeout")
            await ask(app, pilot, "edited question", 2)
            assert replies(app)[-1] == "The question failed: timeout"
            assert lines(app, ".way-on") == [RETRY_ASKS]
            # The answer of the first question stays until the edit has one.
            assert "The watchdog resets the board. [1]" in replies(app)[0]
            await ask(app, pilot, "/retry", 1)
            await pilot.pause()
            asked = [text for text, _brief in session.asked]
            assert asked == ["first question", "edited question", "edited question"]
            assert lines(app, ".question") == ["edited question"]
            assert lines(app, ".way-on") == []
            turns = app.conversation.chat.turns
            assert [turn.question for turn in turns] == ["edited question"]

        talk(session, script)

    def test_a_failed_full_answer_names_more(self) -> None:
        """/retry gave a new brief answer, and not the full one that failed."""
        session = Session()

        async def script(app: ChatApp, pilot: Any) -> None:
            await ask(app, pilot, "why?", 1)
            session.failure = RuntimeError("timeout")
            await ask(app, pilot, "/more", 2)
            assert lines(app, ".way-on") == [MORE_ASKS]
            await ask(app, pilot, "/more", 3)
            await pilot.pause()
            assert lines(app, ".question") == ["why?", "/more", "/more"]
            # Each call reads what the first answer read, and searches nothing.
            assert [text for text, _brief in session.asked] == ["why?"] * 3
            assert lines(app, ".way-on") == []
            assert len(app.conversation.chat.turns) == 1

        talk(session, script)

    def test_with_no_model_set_the_setting_is_the_way_on(self) -> None:
        async def script(app: ChatApp, pilot: Any) -> None:
            assert "`allowed_language_models`" in replies(app)[0]
            assert lines(app, ".way-on") == []

        self.asked(LanguageModelError("No language model is set."), script)

    def test_with_a_model_set_no_setting_shows(self) -> None:
        async def script(app: ChatApp, pilot: Any) -> None:
            assert replies(app) == ["claude is not installed."]
            assert lines(app, ".way-on") == [RETRY_ASKS]

        self.asked(
            LanguageModelError("claude is not installed."),
            script,
            language_model="claude-cli",
        )


class Uncovered(Session):
    """A chat whose tree does not cover the question. The model read two chunks."""

    NEAR = tuple(chunk(f"near{n}", line=n) for n in range(1, 7))

    def ask(self, question: str, *, brief: bool = False, reading=None, **kw) -> Answer:
        self.asked.append((question, brief))
        return Answer(parts=(), covered=False, sources=self.NEAR)


class TestTheClosestSources:
    def test_they_stand_under_a_heading_with_no_number(self) -> None:
        async def script(app: ChatApp, pilot: Any) -> None:
            await ask(app, pilot, "Who feeds the cat?", 1)
            await pilot.pause()
            assert replies(app) == ["The documents do not answer this."]
            assert listed(app) == [
                "Who feeds the cat?",
                "Closest sources",
                *(f"near{n} src/mod.py:{n}-{n + 1} doc" for n in range(1, 7)),
            ]
            box = app.query_one("#sources-box")
            assert box.border_subtitle == "6 closest sources"
            # The short list shows the heading above the first source.
            sources = app.query_one("#sources", ResultList)
            assert sources.scroll_offset.y == 1
            assert app._marked(sources.highlighted) == Uncovered.NEAR[0]

        talk(Uncovered(), script)

    def test_one_opens_as_any_other_source_does(self) -> None:
        async def script(app: ChatApp, pilot: Any) -> None:
            await ask(app, pilot, "Who feeds the cat?", 1)
            opened: list[Any] = []
            app.start_opening = lambda c, _where, _on: opened.append(c)  # type: ignore[method-assign]
            await pilot.press("ctrl+j")
            app.action_open_source()
            assert opened == [Uncovered.NEAR[1]]
            app.action_file(1)
            assert (
                app._marked(app.query_one("#sources", ResultList).highlighted)
                == (Uncovered.NEAR[0])
            )

        talk(Uncovered(), script)

    def test_their_owners_get_their_credit(self) -> None:
        session = Uncovered()
        session.credits = {Path("src/mod.py"): "Data from X."}  # type: ignore[attr-defined]

        async def script(app: ChatApp, pilot: Any) -> None:
            await ask(app, pilot, "Who feeds the cat?", 1)
            assert listed(app)[-1] == "Credit: Data from X."

        talk(session, script)

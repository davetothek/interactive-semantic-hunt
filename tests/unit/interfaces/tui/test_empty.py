"""Verify that each empty screen of the picker and the chat says why, and what helps."""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Input

from ish.application.filters import Filters
from ish.application.freshness import no_index
from ish.application.ports.chunk_source import ChunkSourceError
from ish.application.ports.embedder import EmbedderFailed
from ish.domain.match import Match
from ish.interfaces import completion
from ish.interfaces.tui.app import IshApp, PickList
from ish.settings import Settings
from tests.unit.interfaces.tui.fakes import (
    FakeSession,
    _idle,
    _ready,
    _until,
    chunk,
    empty_text,
)
from tests.unit.interfaces.tui.test_switch import field, told
from tests.unit.interfaces.tui.test_switch_picker import Pickers, names
from tests.unit.interfaces.tui.test_tui_app import count_of, filters_shown, preview_text

TREE = Path("/fw/docs")
MISSING = no_index(TREE)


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


class TestATreeWithNoIndex:
    def missing(self, script: Any, text: str = MISSING, **options: Any) -> Any:
        session = FakeSession(chunks=[])
        session.missing = text

        async def body() -> Any:
            app = IshApp(session, Path("."), debounce_ms=0, **options)
            copies: list[str] = []
            app.copy_to_clipboard = copies.append  # type: ignore[method-assign]
            async with app.run_test(size=(140, 40)) as pilot:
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
            field(app).value = "reset type:"
            await _until(lambda: "type:" in field(app).value)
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

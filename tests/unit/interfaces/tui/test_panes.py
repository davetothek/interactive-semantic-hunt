"""Test the size of the panes, the wheel, and a click on a source.

The pilot of Textual hands a mouse event to the screen and passes the
window by. A drag of a border is read by the window, so ``drag()`` posts
its events to the window, as the driver of a terminal does.
"""

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from textual import events
from textual.pilot import Pilot
from textual.widgets import Input, OptionList, Static

from ish.application.answer import Answer, AnswerPart
from ish.domain.chunk import Chunk
from ish.interfaces.tui.app import IshApp
from ish.interfaces.tui.chat import ChatApp, CitedMarkdown, CitedParagraph
from ish.interfaces.tui.source import Source, SourcePane
from ish.settings import Settings
from tests.unit.interfaces.tui.fakes import (
    WATCHDOG,
    Editor,
    FakeSession,
    Session,
    _ready,
    _until,
    ask,
    chunk,
    empty_text,
)


def run(coro):
    """Run one async body. The suite has no asyncio plugin."""
    return asyncio.run(coro)


class Sources(Session):
    """Answer each question from *count* chunks, each cited once."""

    def __init__(self, count: int) -> None:
        super().__init__()
        self.cited = [
            replace(WATCHDOG, symbol=f"Part{n}", start_line=n, end_line=n + 1)
            for n in range(1, count + 1)
        ]
        for found in self.cited:
            self.texts[found] = f"text of {found.symbol}"

    def ask(self, question: str, *, brief: bool = False, reading=None, **kw) -> Answer:
        super().ask(question, brief=brief, reading=reading, **kw)
        parts = tuple(AnswerPart(f"Claim {c.symbol}.", (c,)) for c in self.cited)
        return Answer(parts=parts, covered=True, sources=tuple(self.cited))

    def preview(self, chunk: Chunk, sent: str | None = None) -> str:
        return self.texts[chunk]


def mouse(kind: type[events.MouseEvent], x: int, y: int, button: int) -> Any:
    """Return an event of the mouse at *x* and *y* of the screen."""
    return kind(None, x, y, 0, 0, button, False, False, False, screen_x=x, screen_y=y)


async def drag(
    app: IshApp | ChatApp,
    pilot: Pilot,
    start: tuple[int, int],
    end: tuple[int, int],
    *,
    button: int = 1,
) -> None:
    """Drag from the cell *start* of the screen to the cell *end*."""
    app.post_message(mouse(events.MouseDown, *start, button))
    app.post_message(mouse(events.MouseMove, *end, button))
    app.post_message(mouse(events.MouseUp, *end, button))
    await pilot.pause()
    await pilot.pause()


def region(app: IshApp | ChatApp, selector: str):
    return app.query_one(selector).region


def rows(app: ChatApp) -> int:
    """Return the rows that the list of sources shows."""
    return app.query_one("#sources", OptionList).size.height


def picker(count: int = 200) -> IshApp:
    """Return a picker of one result, whose source holds *count* lines."""
    text = "".join(f"line_{n} = {n}\n" for n in range(1, count + 1))
    session = FakeSession([replace(chunk("long"), text=text, end_line=count)])
    session.parsed["long"] = text
    return IshApp(session, Path("."))


class TestTheListOfSources:
    def test_a_wide_window_starts_with_the_tall_list(self) -> None:
        """The wide chat showed three sources of ten beside an empty preview."""

        async def body():
            app = ChatApp(Sources(10))
            async with app.run_test(size=(140, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                wide = app.tall, rows(app)
                await pilot.resize_terminal(80, 40)
                await pilot.pause()
                return wide, (app.tall, rows(app))

        # The question and its ten sources, then a fifth of the 40 rows.
        assert run(body()) == ((True, 11), (False, 8))

    @pytest.mark.parametrize("size", [(80, 30), (80, 40), (140, 40)])
    def test_alt_up_and_alt_down_change_the_rows_that_show(
        self, size: tuple[int, int]
    ) -> None:
        """The keys changed the size of the tall list, while the short one showed."""

        async def body():
            app = ChatApp(Sources(30))
            async with app.run_test(size=size) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                found = [rows(app)]
                for key in ("alt+down", "alt+up", "alt+up"):
                    await pilot.press(key)
                    await pilot.pause()
                    found.append(rows(app))
                return found

        first, *others = run(body())
        assert others == [first + 3, first, first - 3]

    def test_a_key_starts_from_the_rows_of_a_list_that_is_not_full(self) -> None:
        async def body():
            app = ChatApp(Sources(4))
            async with app.run_test(size=(140, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                before = rows(app)
                await pilot.press("alt+down")
                await pilot.pause()
                return before, rows(app)

        assert run(body()) == (5, 8)

    @pytest.mark.parametrize("size", [(80, 24), (80, 40), (140, 30)])
    @pytest.mark.parametrize("tall", [True, False])
    def test_the_list_leaves_room_for_the_pane_beside_it(
        self, size: tuple[int, int], tall: bool
    ) -> None:
        async def body():
            app = ChatApp(Sources(60))
            async with app.run_test(size=size) as pilot:
                app.grown = tall
                app.lay_panes()
                await ask(app, pilot, "why?", 1)
                for _ in range(15):
                    await pilot.press("alt+down")
                await pilot.pause()
                other = "#preview" if app.shares_rows() or app._wide else "#messages"
                return region(app, other).height, region(app, "#keys").bottom

        height, bottom = run(body())
        assert height >= 5
        assert bottom == size[1]

    def test_a_size_that_no_longer_fits_comes_back_with_the_terminal(self) -> None:
        async def body():
            app = ChatApp(Sources(60))
            async with app.run_test(size=(140, 50)) as pilot:
                await ask(app, pilot, "why?", 1)
                app.set_list(30)
                await pilot.pause()
                found = [rows(app)]
                for height in (24, 50):
                    await pilot.resize_terminal(140, height)
                    await pilot.pause()
                    found.append(rows(app))
                return found

        assert run(body()) == [30, 12, 30]


class TestTheShareOfThePanes:
    def test_the_chat_shares_its_rows_below_120_columns(self) -> None:
        async def body():
            app = ChatApp(Sources(4))
            async with app.run_test(size=(80, 45)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.press("alt+right")
                short = app.short_lines, app.stack_percent
                await pilot.press("alt+left")
                back = app.short_lines
                await pilot.press("ctrl+s", "alt+left")
                await pilot.pause()
                return short, back, app.stack_percent, region(app, "#side").height

        # The short list has no share, so it gets one row more, or less.
        assert run(body()) == ((6, 66), 5, 61, 24)

    def test_the_picker_shares_both_ways(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(140, 45)) as pilot:
                await _ready(app, pilot)
                await pilot.press("alt+left", "alt+down")
                await pilot.pause()
                wide = region(app, "#preview-pane").width
                await pilot.resize_terminal(80, 45)
                await pilot.pause()
                found = [region(app, "#preview-pane").height]
                for key in ("alt+down", "alt+up", "alt+right"):
                    await pilot.press(key)
                    await pilot.pause()
                    found.append(region(app, "#preview-pane").height)
                return wide, found, app.query_one(Input).value

        wide, found, typed = run(body())
        assert (wide, typed) == (77, "")
        assert found == [20, 18, 20, 22]

    def test_the_picker_hands_its_sizes_to_the_next_one(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(140, 45)) as pilot:
                await _ready(app, pilot)
                await pilot.press("alt+left")
                carried = app.carry(None)  # type: ignore[arg-type]
                return carried.side_percent, carried.stack_percent

        assert run(body()) == (55, 50)


class TestADragOfABorder:
    """The border follows the mouse, cell by cell."""

    @pytest.mark.parametrize("column", [-1, 0])
    def test_between_the_replies_and_the_sources(self, column: int) -> None:
        async def body():
            app = ChatApp(Sources(4))
            async with app.run_test(size=(141, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                found = []
                for by in (-13, 7):
                    side = region(app, "#side")
                    x = side.x + column
                    await drag(app, pilot, (x, 12), (x + by, 20))
                    found.append(region(app, "#side").x - side.x)
                focused = app.focused
                assert focused is not None
                return found, focused.id, app.screen.selections

        assert run(body()) == ([-13, 7], "question", {})

    def test_between_the_replies_and_the_tall_list_below(self) -> None:
        async def body():
            app = ChatApp(Sources(4))
            async with app.run_test(size=(80, 47)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.press("ctrl+s")
                await pilot.pause()
                side = region(app, "#side")
                await drag(app, pilot, (30, side.y), (30, side.y + 5))
                return region(app, "#side").y - side.y

        assert run(body()) == 5

    def test_between_the_replies_and_the_short_list_below(self) -> None:
        async def body():
            app = ChatApp(Sources(30))
            async with app.run_test(size=(80, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                box = region(app, "#sources-box")
                await drag(app, pilot, (30, box.y - 1), (30, box.y - 5))
                return box.y - region(app, "#sources-box").y, app.tall

        assert run(body()) == (4, False)

    @pytest.mark.parametrize("width", [80, 140])
    def test_between_the_list_and_the_marked_source(self, width: int) -> None:
        async def body():
            app = ChatApp(Sources(30))
            async with app.run_test(size=(width, 50)) as pilot:
                app.grown = True
                app.lay_panes()
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                preview = region(app, "#preview")
                x = preview.x + 10
                await drag(app, pilot, (x, preview.y), (x, preview.y + 4))
                return region(app, "#preview").y - preview.y

        assert run(body()) == 4

    @pytest.mark.parametrize("size", [(80, 40), (143, 40)])
    def test_between_the_results_and_the_preview(self, size: tuple[int, int]) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=size) as pilot:
                await _ready(app, pilot)
                await pilot.pause()
                old = region(app, "#preview-pane")
                await drag(app, pilot, (old.x, old.y), (old.x - 6, old.y - 6))
                new = region(app, "#preview-pane")
                return old.x - new.x, old.y - new.y

        assert run(body()) == ((6, 0) if size[0] > 120 else (0, 6))

    def test_a_hidden_preview_has_no_border(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(80, 40)) as pilot:
                await _ready(app, pilot)
                await pilot.press("alt+p")
                await pilot.pause()
                return app.edges()

        assert run(body()) == []

    def test_another_button_or_a_cell_beside_the_border_moves_nothing(self) -> None:
        async def body():
            app = ChatApp(Sources(4))
            async with app.run_test(size=(140, 40)) as pilot:
                x = region(app, "#side").x
                await drag(app, pilot, (x, 12), (x - 9, 12), button=3)
                await drag(app, pilot, (x - 3, 12), (x - 9, 12))
                return app.side_percent

        assert run(body()) == 50

    def test_a_button_that_went_up_elsewhere_ends_the_drag(self) -> None:
        async def body():
            app = ChatApp(Sources(4))
            async with app.run_test(size=(140, 40)) as pilot:
                x = region(app, "#side").x
                app.post_message(mouse(events.MouseDown, x, 12, 1))
                app.post_message(mouse(events.MouseMove, x - 10, 12, 0))
                app.post_message(mouse(events.MouseMove, x - 20, 12, 1))
                await pilot.pause()
                return app.side_percent

        assert run(body()) == 50

    def test_a_screen_over_the_window_keeps_its_mouse(self) -> None:
        async def body():
            app = ChatApp(Sources(4))
            async with app.run_test(size=(140, 40)) as pilot:
                x = region(app, "#side").x
                await pilot.press("f1")
                await pilot.pause()
                await drag(app, pilot, (x, 12), (x - 9, 12))
                return app.side_percent

        assert run(body()) == 50


async def turn(pilot: Pilot, pane: SourcePane, kind: Any, steps: int) -> int:
    """Turn the wheel over *pane*, and return the top of its view."""
    for _ in range(steps):
        await pilot._post_mouse_events([kind], pane, offset=(5, 3))
    await pilot.pause()
    assert isinstance(pane.content, Source)
    return pane.content.top


class TestTheWheel:
    def test_it_moves_the_view_of_the_picker_and_stops_at_the_end(self) -> None:
        async def body():
            app = picker(60)
            async with app.run_test(size=(80, 30)) as pilot:
                await _ready(app, pilot)
                await pilot.pause()
                pane = app.query_one("#preview-pane", SourcePane)
                down = await turn(pilot, pane, events.MouseScrollDown, 2)
                back = await turn(pilot, pane, events.MouseScrollUp, 1)
                end = await turn(pilot, pane, events.MouseScrollDown, 40)
                assert isinstance(pane.content, Source)
                last = pane.content.count - pane.size.height
                await pilot.press("alt+j")
                past = pane.content.top
                stays = await turn(pilot, pane, events.MouseScrollDown, 1)
                return down, back, end == last, past > last, stays == past

        assert run(body()) == (6, 3, True, True, True)

    def test_a_new_theme_keeps_the_view(self) -> None:
        async def body():
            app = picker(60)
            async with app.run_test(size=(80, 30)) as pilot:
                await _ready(app, pilot)
                await pilot.pause()
                pane = app.query_one("#preview-pane", SourcePane)
                await turn(pilot, pane, events.MouseScrollDown, 2)
                await pilot.press("ctrl+t")
                await pilot.pause()
                assert isinstance(pane.content, Source)
                return pane.content.top

        assert run(body()) == 6

    def test_a_pane_with_no_source_stays(self) -> None:
        async def body():
            app = IshApp(FakeSession([]), Path("."))
            async with app.run_test(size=(80, 30)) as pilot:
                await _ready(app, pilot)
                pane = app.query_one("#preview-pane", SourcePane)
                await pilot._post_mouse_events([events.MouseScrollDown], pane)
                await _until(lambda: empty_text(app))
                return str(pane.content), empty_text(app)

        assert run(body()) == ("", "The index holds no chunk yet.")


def shown(app: ChatApp) -> str | None:
    """Return the source that the preview shows, or None while it is hidden."""
    pane = app.query_one("#preview", Static)
    if not pane.display:
        return None
    assert isinstance(pane.content, Source)
    return pane.content.code


class TestAClickOnASource:
    def test_it_shows_the_source(self) -> None:
        async def body():
            app = ChatApp(Sources(4))
            async with app.run_test(size=(140, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                await pilot.click("#sources", offset=(5, 3))
                await pilot.pause()
                return shown(app)

        assert run(body()) == "text of Part3"

    def test_it_grows_the_short_list_once_no_second_click_came(self) -> None:
        async def body():
            app = ChatApp(Sources(4))
            async with app.run_test(size=(80, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                await pilot.click("#sources", offset=(5, 2))
                at_once = app.tall
                await _until(lambda: app.tall)
                await pilot.pause()
                return at_once, shown(app)

        assert run(body()) == (False, "text of Part2")

    @pytest.mark.parametrize("size", [(80, 40), (140, 40)])
    def test_a_double_click_opens_it(
        self, tmp_path: Path, monkeypatch, size: tuple[int, int]
    ) -> None:
        # Textual counts two clicks as one double click only when they come within
        # 0.5 s of the real clock. A slow machine needs more time.
        monkeypatch.setattr(ChatApp, "CLICK_CHAIN_TIME_THRESHOLD", 60.0)
        session = Sources(4)
        path = tmp_path / "boot.md"
        path.write_text("one\ntwo\nthree\nfour\nfive\n")
        session.cited = [replace(c, path=path) for c in session.cited]
        session.texts = {c: str(c.symbol) for c in session.cited}
        editor = Editor()

        async def body():
            from contextlib import nullcontext

            app = ChatApp(
                session, environ={"EDITOR": "vi"}, run=editor, leave=nullcontext
            )
            async with app.run_test(size=size) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                await pilot.double_click("#sources", offset=(5, 3))
                await _until(lambda: editor.calls)
                return app.tall

        # The list keeps its rows under the mouse, tall or short.
        assert run(body()) is (size[0] > 120)
        assert editor.calls == [["vi", "+3", str(path)]]

    def test_a_question_or_another_pane_shows_nothing(self) -> None:
        async def body():
            app = ChatApp(Sources(4))
            app.CLICK_CHAIN_TIME_THRESHOLD = 0.01
            async with app.run_test(size=(80, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                await pilot.click("#sources", offset=(5, 0))
                await pilot.click("#status")
                await asyncio.sleep(0.05)
                await pilot.pause()
                return app.tall

        assert run(body()) is False


async def click_on(app: ChatApp, pilot: Pilot, reply: int, text: str) -> None:
    """Click on *text* in the reply number *reply*."""
    paragraph = list(app.query(CitedMarkdown))[reply].query_one(CitedParagraph)
    at = str(paragraph.content).index(text)
    await pilot.click(paragraph, offset=(at + 1, 0))
    await pilot.pause()


class TestAClickOnACitation:
    @pytest.mark.parametrize("width", [100, 140])
    def test_it_shows_the_source_of_that_reply(self, width: int) -> None:
        session = Sources(3)

        async def body():
            app = ChatApp(session)
            async with app.run_test(size=(width, 60)) as pilot:
                await ask(app, pilot, "why?", 1)
                session.cited = [replace(c, symbol="New") for c in session.cited[:1]]
                session.texts[session.cited[0]] = "text of New"
                await ask(app, pilot, "and then?", 2)
                await pilot.pause()
                before = shown(app)
                await click_on(app, pilot, 0, "[2]")
                first = shown(app)
                await click_on(app, pilot, 1, "[1]")
                return before, first, shown(app)

        before, first, second = run(body())
        assert before == (None if width < 120 else "text of New")
        assert (first, second) == ("text of Part2", "text of New")

    def test_a_word_or_a_number_with_no_source_shows_nothing(self) -> None:
        async def body():
            app = ChatApp(Sources(2))
            async with app.run_test(size=(100, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                await click_on(app, pilot, 0, "Claim")
                reply = app.query_one(CitedMarkdown)
                # The reply still comes, so its sources are not listed yet.
                reply.rows = range(0)
                await click_on(app, pilot, 0, "[2]")
                return app.tall

        assert run(body()) is False


class TestTheKeysNameTheSizes:
    """ctrl+s had no hint in the normal mode, so nobody found it."""

    @pytest.mark.parametrize("keymap", ["standard", "vim"])
    def test_ctrl_s_shows_at_80_columns_in_each_mode(self, keymap: str) -> None:
        session = Session()
        session.settings = Settings(tui_keymap=keymap)

        async def body():
            app = ChatApp(session)
            async with app.run_test(size=(80, 30)) as pilot:
                bar = app.query_one("#keys", Static)
                found = [str(bar.content)]
                await pilot.press("escape")
                await pilot.pause()
                found.append(str(bar.content))
                await pilot.press("ctrl+s")
                await pilot.pause()
                return [*found, str(bar.content)]

        insert, other, grown = run(body())
        assert "^s more sources" in insert
        assert "^s more sources" in other
        assert "^s fewer sources" in grown

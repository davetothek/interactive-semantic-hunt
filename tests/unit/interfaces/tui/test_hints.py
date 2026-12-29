"""Test the hints of a window: a click on a key, the focus, F1, and the copies.

The pilot of Textual hands an event of the mouse to the screen and passes the
window by. The window reads a click on a hint, so ``click()`` posts its events
to the window, as the driver of a terminal does.
"""

import asyncio
import threading
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest
from textual import events
from textual.containers import Vertical
from textual.geometry import Region
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, SelectionList, Static

from ish.application.answer import Answer
from ish.interfaces.places import Opened, Place, Places
from ish.interfaces.tui.app import IshApp
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.frame import RESIZE, fitting, one_line_each
from ish.interfaces.tui.hints import Hint, hint_at, show_on_border
from ish.interfaces.tui.question import QuestionField
from ish.interfaces.tui.screens import ConfirmScreen, KeysScreen, SettingsScreen
from ish.interfaces.vocabulary import CHAT_HELP, ChatAction
from ish.settings import Settings
from tests.unit.interfaces.tui.fakes import (
    Editor,
    FakeSession,
    Session,
    _ready,
    _until,
    ask,
    replies,
)
from tests.unit.interfaces.tui.test_chat import kept_store
from tests.unit.interfaces.tui.test_keys import (
    highlighted,
    key_groups,
    keys_text,
    notices,
    numbered,
    vim_picker,
    vim_session,
)
from tests.unit.interfaces.tui.test_panes import Sources, mouse

Window = IshApp | ChatApp


def run(coro):
    """Run one async body. The suite has no asyncio plugin."""
    return asyncio.run(coro)


def picker(count: int = 6) -> IshApp:
    return IshApp(FakeSession(numbered(count)), Path("."))


def cell_of(app: Window, selector: str, text: str) -> tuple[int, int]:
    """Return a cell of the screen inside *text* of the last line of *selector*."""
    widget = app.screen.query(selector).last()
    region = widget.region
    last = Region(0, region.height - 1, region.width, 1)
    line = widget.render_lines(last)[0].text
    assert text in line, line
    return region.x + line.rindex(text) + 1, region.bottom - 1


async def click(app: Window, pilot, selector: str, text: str) -> None:
    """Click on *text* of the last line of *selector*, as a terminal does."""
    at = cell_of(app, selector, text)
    app.post_message(mouse(events.MouseDown, *at, 1))
    app.post_message(mouse(events.MouseUp, *at, 1))
    await pilot.pause()
    await pilot.pause()


def style_of(app: Window, selector: str, text: str) -> tuple[bool, bool]:
    """Return whether *text* of *selector* shows bold, and with a line below."""
    x, y = cell_of(app, selector, text)
    widget = app.screen.query(selector).last()
    line = widget.render_lines(Region(0, y - widget.region.y, widget.region.width, 1))
    [segment] = line[0].crop(x - widget.region.x, x - widget.region.x + 1)
    assert segment.style is not None
    return bool(segment.style.bold), bool(segment.style.underline)


def border_of(app: Window, selector: str) -> str:
    """Return the color of the border of *selector*, as the theme names it."""
    color = app.query_one(selector).styles.border_top[1]
    named = {
        app.theme_variables[name]: name
        for name in ("border-blurred", "secondary", "accent")
    }
    return named.get(color.hex, color.hex)


def type_at_once(app: Window, *keys: events.Key) -> None:
    """Post *keys* with no pause between them, as a slow connection gives them."""
    for key in keys:
        app.post_message(key)


def with_places(session: Session) -> ChatApp:
    """Return a chat that can go to another tree, as ``ish chat`` starts it."""

    def no_other(_name: object) -> Opened:
        raise AssertionError("The test opens no other place")

    places = Places(Opened(session), open_tree=no_other, open_server=no_other)
    return ChatApp(session, places=places)


class TestAClickOnAKeyOfTheBar:
    def test_it_runs_the_action_and_the_query_keeps_the_focus(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(120, 24)) as pilot:
                await _ready(app, pilot)
                grouped = app.grouped
                await click(app, pilot, "#keys", "^g")
                assert app.grouped is not grouped
                await click(app, pilot, "#keys", "hide preview")
                assert "alt+p preview" in keys_text(app)
                assert app.query_one(Input).has_focus
                await click(app, pilot, "#keys", "keys")
                assert isinstance(app.screen, KeysScreen)

        run(body())

    def test_a_click_between_two_keys_runs_nothing(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                ran: list[str] = []
                app.run_hint = ran.append  # type: ignore[method-assign]
                x, y = cell_of(app, "#keys", "copy  ^l")
                seen = []
                # The last letter of "copy", the two blanks, and the next key.
                for column in range(x + 2, x + 6):
                    app.post_message(mouse(events.MouseDown, column, y, 1))
                    app.post_message(mouse(events.MouseUp, column, y, 1))
                    await pilot.pause()
                    seen.append(len(ran))
                assert hint_at(app.screen, 500, 500) is None
                return seen, ran

        seen, ran = run(body())
        assert seen == [1, 1, 1, 2]
        assert ran[0] == "copy_place"
        assert ran[1] != "copy_place"

    def test_a_press_that_leaves_the_key_runs_nothing(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                on = cell_of(app, "#keys", "keys")
                off = cell_of(app, "#keys", "complete")
                for way in ((off,), (off, on), (on,)):
                    app.post_message(mouse(events.MouseDown, *on, 1))
                    for cell in way:
                        app.post_message(mouse(events.MouseMove, *cell, 1))
                    app.post_message(mouse(events.MouseUp, *way[-1], 1))
                    await pilot.pause()
                    await pilot.pause()
                    yield isinstance(app.screen, KeysScreen)

        async def seen():
            return [opened async for opened in body()]

        assert run(seen()) == [False, False, True]

    @pytest.mark.parametrize("vim", [False, True])
    def test_each_key_of_each_bar_names_an_action_of_the_window(self, vim) -> None:
        """A misspelled action would make a click that does nothing."""

        async def body(app: Window):
            shown: list[Hint] = []
            bar = app.key_bar

            def keep(keys, **kw) -> None:
                shown.extend(keys)
                bar(keys, **kw)

            app.key_bar = keep  # type: ignore[method-assign]
            async with app.run_test(size=(140, 40)) as pilot:
                if isinstance(app, IshApp):
                    await _ready(app, pilot)
                app.show_keys()
                if vim:
                    await pilot.press("escape")
                    await pilot.pause()
            return shown

        keymap = Settings(tui_keymap="vim" if vim else "standard")
        for app in (
            IshApp(FakeSession(settings=keymap), Path(".")),
            ChatApp(vim_session() if vim else Session()),
        ):
            shown = run(body(app))
            assert shown
            for hint in shown:
                name = hint.action.partition("(")[0]
                assert name, hint
                assert hasattr(app, f"action_{name}"), hint


class TestAClickOnAKeyOfABorder:
    def test_the_border_of_the_results_groups_them(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                box = app.query_one("#results-list")
                before = str(box.border_subtitle)
                await click(app, pilot, "#results-list", before)
                assert app.query_one(Input).has_focus
                return before, str(box.border_subtitle)

        assert run(body()) == ("^g group by file", "^g flat list")

    def test_the_border_of_the_chat_lists_the_kept_chats(self, tmp_path) -> None:
        async def body():
            session = Session()
            kept_store(tmp_path, session, "boot")
            app = ChatApp(session)
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                await click(app, pilot, "#messages", "^l chats")
                shown = type(app.screen).__name__
                await click(app, pilot, "Vertical", "esc close")
                return shown, isinstance(app.screen, ModalScreen)

        assert run(body()) == ("ChatsScreen", False)

    def test_the_border_of_the_question_sends_it(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 24)) as pilot:
                field = app.query_one("#question", QuestionField)
                field.value = "why?"
                await click(app, pilot, "#ask-box", "↵ send")
                await _until(lambda: len(replies(app)) == 1 and not app.answering)
                return field.has_focus, app.session.asked[0][0]

        assert run(body()) == (True, "why?")

    def test_send_takes_the_marked_command_of_the_list(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.press("/", "m", "o", "d")
                await pilot.pause()
                await click(app, pilot, "#ask-box", "↵ send")
                return app.query_one("#question", QuestionField).value

        assert run(body()) == "/model "

    def test_a_click_on_stop_stops_the_answer(self) -> None:
        release = threading.Event()

        class Slow(Session):
            def ask(self, question: str, **kw) -> Answer:
                release.wait(10)
                return super().ask(question, **kw)

        async def body():
            app = ChatApp(Slow())
            async with app.run_test(size=(80, 24)) as pilot:
                app.query_one("#question", QuestionField).value = "why?"
                await pilot.press("enter")
                await _until(lambda: app.answering)
                await pilot.pause()
                try:
                    await click(app, pilot, "#ask-box", "esc stop")
                    await _until(lambda: not app.answering)
                finally:
                    release.set()
                return str(app.query_one("#ask-box").border_subtitle)

        assert run(body()) == "↵ send"

    def test_a_hint_that_the_border_cuts_takes_no_click_past_its_end(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                box = app.query_one("#results-list")
                show_on_border(box, "x" * 70, "", Hint("^g", "a long text", "group"))
                await pilot.pause()
                y = box.region.bottom - 1
                found = [hint_at(app.screen, x, y) for x in range(80)]
                return ["g" if hint else "." for hint in found]

        # The text shows as 70 letters, a dot, and the first letter of the hint.
        assert "".join(run(body())) == "." * 76 + "g" + "." * 3


class TestTheMouseOverAKey:
    def test_a_line_shows_below_it_until_the_mouse_leaves(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                places = (("#keys", "keys"), ("#messages", "chats"), ("#keys", "new"))
                seen = []
                for place in places:
                    at = cell_of(app, *place)
                    app.post_message(mouse(events.MouseMove, *at, 0))
                    await pilot.pause()
                    seen.append([style_of(app, *each)[1] for each in places])
                app.post_message(mouse(events.MouseMove, 5, 5, 0))
                await pilot.pause()
                seen.append([style_of(app, *each)[1] for each in places])
                return seen

        assert run(body()) == [
            [True, False, False],
            [False, True, False],
            [False, False, True],
            [False, False, False],
        ]

    def test_the_line_stays_when_the_bar_is_written_again(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                at = cell_of(app, "#keys", "chats")
                app.post_message(mouse(events.MouseMove, *at, 0))
                await pilot.pause()
                app.show_keys()
                await pilot.pause()
                return style_of(app, "#keys", "chats")

        assert run(body()) == (True, True)


class TestTheBarOfTheChat:
    def bar(self, app: ChatApp, width: int) -> str:
        async def body():
            async with app.run_test(size=(width, 24)) as pilot:
                await pilot.pause()
                return keys_text(app)

        return run(body())

    def test_a_narrow_bar_drops_the_least_important_whole_entries(self) -> None:
        entries = self.bar(ChatApp(Session()), 200).split("  ")
        assert entries == [
            "^o open",
            "^y copy",
            "↵ ask",
            "f1 keys",
            "/ commands",
            "^l chats",
            "^n new",
            "^f filters",
            "^g large",
            "^s fewer sources",
            "alt+arrows resize",
            "^t theme",
            "^q quit",
        ]
        before = len(entries)
        for width in range(140, 18, -7):
            kept = self.bar(ChatApp(Session()), width).split("  ")
            named = {entry.replace("more", "fewer") for entry in kept}
            assert named <= set(entries), width
            assert {"f1 keys", "^q quit"} <= named, width
            if "alt+arrows resize" in named:
                assert {"^l chats", "^n new"} <= named
            assert len(kept) <= before
            before = len(kept)

    def test_80_columns_name_the_chats_and_the_new_chat(self) -> None:
        kept = self.bar(ChatApp(Session()), 80)
        assert "^l chats  ^n new" in kept
        assert "resize" not in kept

    def test_the_way_out_and_the_keys_go_last(self) -> None:
        keys = [
            Hint("a", "one", "open"),
            Hint("f1", "keys", "keys"),
            Hint("b", "two", "x", 3),
            Hint("c", "three", "x", 4),
            RESIZE,
            Hint("i", "insert", "insert"),
            Hint("q", "quit", "quit"),
        ]
        cuts = [
            [hint.key for hint in fitting(keys, width, front=2, back=2)]
            for width in (70, 52, 42, 35, 25, 16, 8)
        ]
        assert cuts == [
            ["a", "f1", "b", "c", "alt+arrows", "i", "q"],
            ["a", "f1", "b", "c", "i", "q"],
            ["a", "f1", "c", "i", "q"],
            ["a", "f1", "i", "q"],
            ["f1", "i", "q"],
            ["f1", "q"],
            ["q"],
        ]

    def test_a_click_on_commands_lists_them(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(140, 30)) as pilot:
                await pilot.pause()
                field = app.query_one("#question", QuestionField)
                await click(app, pilot, "#keys", "commands")
                listed = field.value, app.query_one("#slash").display
                field.value = "why?"
                await click(app, pilot, "#keys", "commands")
                return listed, field.value, notices(app)

        listed, kept, said = run(body())
        assert listed == ("/", True)
        assert kept == "why?"
        assert "Send or clear the question first. A command stands alone." in said

    @pytest.mark.parametrize("closed", [False, True])
    def test_a_second_click_on_commands_keeps_the_list_open(self, closed) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(140, 30)) as pilot:
                await pilot.pause()
                await click(app, pilot, "#keys", "commands")
                listed = app.query_one("#slash", OptionList)
                await pilot.press("down", "down")
                marked = listed.highlighted
                if closed:
                    await pilot.press("escape")
                    await pilot.pause()
                    assert not listed.display
                await click(app, pilot, "#keys", "commands")
                same = listed.highlighted == marked
                return app.field.value, listed.display, same, notices(app)

        # A list that Esc closed opens again, with no mark.
        assert run(body()) == ("/", True, not closed, [])

    @pytest.mark.parametrize("keymap", ["standard", "vim"])
    def test_80_columns_with_the_key_of_the_trees_name_what_the_changelog_says(
        self, keymap
    ) -> None:
        """``ish chat`` gives the window its places, so the bar has one key more."""
        session = Session()
        session.settings = Settings(tui_keymap=keymap)

        async def body():
            app = with_places(session)
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                found = [keys_text(app).split("  ")]
                await pilot.press("escape")
                await pilot.pause()
                await pilot.resize_terminal(140, 24)
                await pilot.pause()
                wide = keys_text(app)
                await pilot.resize_terminal(80, 24)
                await pilot.pause()
                border = str(app.query_one("#messages").border_subtitle)
                return [*found, keys_text(app).split("  ")], wide, border

        (insert, other), wide, border = run(body())
        for shown in (insert, wide.split("  ")):
            assert {"^r tree", "^l chats", "^n new"} <= set(shown)
        if keymap == "vim":
            assert {"^r tree", "^s more sources", "q quit"} <= set(other)
        else:
            assert other == insert
        # The box of the replies names the kept chats in each mode.
        assert border == "^l chats"


class TestTheListOfTheKeys:
    """The list on F1 floats over the window, under headings."""

    @staticmethod
    async def opened(app: Window, pilot) -> None:
        if isinstance(app, IshApp):
            await _ready(app, pilot)
        await pilot.press("f1")
        await pilot.pause()

    def test_the_keys_of_the_chat_stand_under_their_headings(self) -> None:
        async def body(app: ChatApp):
            async with app.run_test(size=(140, 80)) as pilot:
                await self.opened(app, pilot)
                return key_groups(app)

        groups = run(body(ChatApp(Session())))
        assert list(groups) == ["Question", "Sources", "Preview", "Chats", "View"]
        assert groups["Chats"][:2] == ["ctrl+l", "ctrl+l then p"]
        vim = run(body(ChatApp(vim_session())))
        assert list(vim)[-1] == "Normal mode"

    @pytest.mark.parametrize("vim", [False, True])
    def test_each_action_shows_once(self, vim) -> None:
        settings = Settings(tui_keymap="vim" if vim else "standard")
        for app in (
            IshApp(FakeSession(settings=settings), Path(".")),
            ChatApp(vim_session() if vim else Session()),
        ):

            async def body(app=app):
                async with app.run_test(size=(80, 24)):
                    return app.key_help()

            rows = [row for part in run(body()).values() for row in part]
            assert len({does for _key, does in rows}) == len(rows)

    def test_the_actions_of_a_chat_have_the_words_of_every_front_end(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 24)):
                return app.key_help()

        texts = {does for rows in run(body()).values() for _key, does in rows}
        assert {CHAT_HELP[action] for action in ChatAction} <= texts

    def test_the_keys_of_one_action_share_a_line_while_they_fit(self) -> None:
        rows = [("a", "go"), ("b", "stop"), ("c", "go"), ("ctrl+shift+left", "go")]
        assert one_line_each(rows) == [("a, c, ctrl+shift+left", "go"), ("b", "stop")]
        assert one_line_each([*rows, ("d", "go")])[0] == (
            "a, c, ctrl+shift+left\nd",
            "go",
        )

    def test_a_long_text_goes_on_below_its_own_column(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(60, 24)) as pilot:
                await self.opened(app, pilot)
                text = str(app.screen.query_one("#key-list", Static).content)
                box = app.screen.query_one(Vertical)
                narrow = text.splitlines(), box.content_size.width
                await pilot.resize_terminal(140, 24)
                await pilot.pause()
                wide = str(app.screen.query_one("#key-list", Static).content)
                return narrow, len(wide.splitlines())

        (rows, width), wide = run(body())
        at = next(n for n, row in enumerate(rows) if row.startswith("enter "))
        column = rows[at].index("ask the question")
        assert rows[at + 1][:column].strip() == ""
        assert rows[at + 1][column] != " "
        assert max(map(len, rows)) <= width
        assert wide < len(rows)

    @pytest.mark.parametrize("key", ["f1", "escape", "q"])
    def test_a_key_closes_it(self, key) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(80, 24)) as pilot:
                await self.opened(app, pilot)
                assert isinstance(app.screen, KeysScreen)
                await pilot.press(key)
                await pilot.pause()
                return isinstance(app.screen, KeysScreen), app._exit

        assert run(body()) == (False, False)

    def test_a_click_outside_closes_it_and_one_inside_does_not(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(120, 24)) as pilot:
                await self.opened(app, pilot)
                box = app.screen.query_one(Vertical).region
                seen = []
                for cell in ((box.x + 4, box.y + 3), (1, 5)):
                    app.post_message(mouse(events.MouseDown, *cell, 1))
                    app.post_message(mouse(events.MouseUp, *cell, 1))
                    await pilot.pause()
                    await pilot.pause()
                    seen.append(isinstance(app.screen, KeysScreen))
                return tuple(seen)

        assert run(body()) == (True, False)

    def test_its_border_scrolls_it_and_closes_it(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(80, 24)) as pilot:
                await self.opened(app, pilot)
                box = app.screen.query_one(Vertical)
                await click(app, pilot, "Vertical", "↑↓ more")
                moved = box.scroll_y
                await click(app, pilot, "Vertical", "any other key")
                return moved > 0, isinstance(app.screen, KeysScreen)

        assert run(body()) == (True, False)


class TestTheBordersOfTheOtherScreens:
    def test_the_settings_change_and_close(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(100, 30)) as pilot:
                await _ready(app, pilot)
                await pilot.press("f2")
                await pilot.pause()
                theme = app.theme
                await click(app, pilot, "Vertical", "change")
                changed = app.theme != theme
                await click(app, pilot, "Vertical", "esc close")
                return changed, isinstance(app.screen, SettingsScreen)

        assert run(body()) == (True, False)

    @pytest.mark.parametrize(
        ("text", "answer"), [("y yes", True), ("any other key no", False)]
    )
    def test_a_question_takes_its_answer(self, text, answer) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(100, 30)) as pilot:
                await _ready(app, pilot)
                got: list[bool | None] = []
                app.push_screen(ConfirmScreen("Delete", "Delete it?"), got.append)
                await pilot.pause()
                await click(app, pilot, "Vertical", text)
                return got

        assert run(body()) == [answer]


class TestTheMouseInThePicker:
    """One click marks a result and shows it. A double click opens it."""

    def test_a_click_marks_a_result_and_shows_its_preview(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.click("#results-list", offset=(6, 4))
                await _until(
                    lambda: ":4" in str(app.query_one("#preview-pane").border_title)
                )
                field = app.query_one(Input)
                await pilot.press("x")
                return highlighted(app), app._exit, field.has_focus, field.value

        assert run(body()) == (3, False, True, "x")

    def test_a_double_click_opens_it(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.double_click("#results-list", offset=(6, 4))
                await pilot.pause()
            return app

        app = run(body())
        assert app.return_value is not None
        assert app.return_value[0].symbol == "sym3"

    def test_a_click_on_the_name_of_a_file_or_below_the_list_marks_nothing(
        self,
    ) -> None:
        async def body():
            settings = Settings(tui_group="grouped")
            app = IshApp(FakeSession(numbered(3), settings=settings), Path("."))
            async with app.run_test(size=(80, 40)) as pilot:
                await _ready(app, pilot)
                assert app.grouped
                before = highlighted(app)
                for row in (1, 8):
                    await pilot.double_click("#results-list", offset=(6, row))
                    await pilot.pause()
                return highlighted(app) == before, app._exit

        assert run(body()) == (True, False)


class TestTheBoxWithTheFocus:
    @pytest.mark.parametrize(
        ("place", "side"),
        [("/tree", "accent"), ("https://ish.example.com/mcp", "secondary")],
    )
    def test_it_takes_the_color_of_the_side(self, place, side) -> None:
        async def body():
            app = ChatApp(Session())
            app.place = Place(place)
            boxes = ("#ask-box", "#messages", "#sources-box")
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                seen = []
                for _ in range(4):
                    seen.append([border_of(app, box) for box in boxes])
                    await pilot.press("tab")
                    await pilot.pause()
                return seen

        quiet = "border-blurred"
        assert run(body()) == [
            [side, quiet, quiet],
            [quiet, side, quiet],
            [quiet, quiet, side],
            [side, quiet, quiet],
        ]

    @pytest.mark.parametrize("width", [80, 140])
    @pytest.mark.parametrize(
        ("place", "side"),
        [("/tree", "accent"), ("https://ish.example.com/mcp", "secondary")],
    )
    def test_the_filters_take_it_too(self, place, side, width) -> None:
        async def body():
            app = ChatApp(Session())
            app.place = Place(place)
            async with app.run_test(size=(width, 40)) as pilot:
                await pilot.press("ctrl+f")
                await pilot.pause()
                seen = [border_of(app, "#filters-box")]
                for _ in range(2):
                    # From the types to the title of the filters, and to the chat.
                    await pilot.press("shift+tab")
                    await pilot.pause()
                    seen.append(border_of(app, "#filters-box"))
                return seen

        assert run(body()) == [side, side, "border-blurred"]

    def test_a_screen_over_the_window_leaves_the_field_as_it_is(self) -> None:
        async def body():
            app = picker()
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("f2")
                await pilot.pause()
                return app.screen_stack[0].query_one(".field").has_class("quiet")

        assert run(body()) is False


class TestALetterOnAListTypesInTheField:
    """A key that prints goes from a list or the replies to the question."""

    @pytest.mark.parametrize("tabs", [1, 2])
    @pytest.mark.parametrize("vim", [False, True])
    def test_it_goes_back_to_the_question(self, tabs, vim) -> None:
        async def body():
            app = ChatApp(vim_session() if vim else Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                field = app.query_one("#question", QuestionField)
                for _ in range(tabs):
                    await pilot.press("tab")
                await pilot.pause()
                # Under vim, Tab starts the normal mode, where i is a command.
                away = field.has_focus
                await pilot.press(*(["i"] if vim else []), "h", "i")
                await pilot.pause()
                return away, field.has_focus, field.value

        assert run(body()) == (False, True, "hi")

    def test_the_insert_mode_of_vim_on_a_list_types_too(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.press("tab")
                await pilot.pause()
                app.modes.normal = False
                await pilot.press("j")
                await pilot.pause()
                return app.query_one("#question", QuestionField).value

        assert run(body()) == "j"

    def test_the_normal_mode_of_vim_keeps_its_keys(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.press("tab", "j", "k")
                await pilot.pause()
                field = app.query_one("#question", QuestionField)
                return app.modes.normal, field.has_focus, field.value

        assert run(body()) == (True, False, "")

    @pytest.mark.parametrize("box", ["#sources", "#messages"])
    @pytest.mark.parametrize("vim", [False, True])
    def test_a_key_with_alt_stays_on_the_list_and_scrolls_the_source(
        self, box, vim
    ) -> None:
        """A terminal sends alt+j as Escape and j, so the key has a character."""
        moved: list[int] = []

        class Watched(ChatApp):
            def action_preview(self, direction: int) -> None:
                moved.append(direction)

        async def body():
            app = Watched(vim_session() if vim else Session())
            async with app.run_test(size=(140, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one(box).focus()
                await pilot.pause()
                for key in ("j", "k", "x"):
                    type_at_once(app, events.Key(f"alt+{key}", key))
                    await pilot.pause()
                assert app.focused is not None
                return app.focused.id, app.field.value

        assert run(body()) == (box.removeprefix("#"), "")
        assert moved == [1, -1]

    @pytest.mark.parametrize("how", ["tab", "shift+tab", "click"])
    def test_a_command_of_vim_right_after_the_focus_moved_types_nothing(
        self, how
    ) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                assert not app.modes.normal
                if how != "click":
                    type_at_once(app, events.Key(how, None))
                else:
                    x, y = app.query_one("#messages").region.offset + (4, 2)
                    app.post_message(mouse(events.MouseDown, x, y, 1))
                    app.post_message(mouse(events.MouseUp, x, y, 1))
                type_at_once(app, events.Key("j", "j"), events.Key("j", "j"))
                await pilot.pause()
                assert app.focused is not None
                return app.focused.id, app.modes.normal, app.field.value

        box = "sources" if how == "shift+tab" else "messages"
        assert run(body()) == (box, True, "")

    def test_tab_ends_a_chord_of_vim(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.press("tab", "g")
                await pilot.pause()
                waits = app.modes.pending
                await pilot.press("tab")
                await pilot.pause()
                return waits, app.modes.pending

        assert run(body()) == ("g", "")

    def test_a_text_right_after_i_types_in_the_question(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.press("tab")
                await pilot.pause()
                await pilot.press("i")
                type_at_once(app, *(events.Key(each, each) for each in "hij"))
                await pilot.pause()
                return app.modes.normal, app.field.value

        assert run(body()) == (False, "hij")

    @pytest.mark.parametrize("vim", [False, True])
    def test_a_letter_on_the_title_of_the_filters_types_too(self, vim) -> None:
        async def body():
            app = ChatApp(vim_session() if vim else Session())
            async with app.run_test(size=(80, 40)) as pilot:
                await pilot.press("ctrl+f")
                await pilot.pause()
                await pilot.press("shift+tab")
                await pilot.pause()
                title = app.focused
                await pilot.press("space")
                await pilot.pause()
                kept = app.focused is title, app.field.value
                await pilot.press("enter")
                await pilot.pause()
                folded = app.query_one("#filters-box").has_class("-collapsed")
                await pilot.press(*(["i"] if vim else []), "h", "i")
                await pilot.pause()
                return kept, folded, app.field.has_focus, app.field.value

        assert run(body()) == ((True, ""), True, True, "hi")

    def test_space_on_a_filter_ticks_it(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 40)) as pilot:
                types = app.query_one("#types", SelectionList)
                await _until(lambda: types.option_count > 0)
                await pilot.press("ctrl+f")
                await pilot.pause()
                await pilot.press("down", "space")
                await pilot.pause()
                assert types.highlighted is not None
                marked = types.get_option_at_index(types.highlighted).value
                return types.selected == [marked], types.has_focus, app.field.value

        assert run(body()) == (True, True, "")


class TestEnterOnASourceOpensIt:
    """Enter on the list of sources opens the marked source, and the keys say so."""

    def test_enter_opens_the_marked_source(self, tmp_path) -> None:
        session = Sources(5)
        path = tmp_path / "boot.md"
        path.write_text("one\ntwo\nthree\nfour\nfive\nsix\n")
        session.cited = [replace(c, path=path) for c in session.cited]
        session.texts = {c: str(c.symbol) for c in session.cited}
        editor = Editor()

        async def body():
            app = ChatApp(
                session, environ={"EDITOR": "vi"}, run=editor, leave=nullcontext
            )
            async with app.run_test(size=(100, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.press("tab", "tab", "down", "down")
                await pilot.pause()
                assert app.focused is app.query_one("#sources", OptionList)
                await pilot.press("enter")
                await _until(lambda: bool(editor.calls))

        run(body())
        assert editor.calls == [["vi", "+3", str(path)]]

    @pytest.mark.parametrize("vim", [False, True])
    def test_the_bar_and_the_box_name_what_enter_does(self, vim) -> None:
        async def body():
            app = ChatApp(vim_session() if vim else Session())
            async with app.run_test(size=(140, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                ran: list[str] = []
                app.run_hint = ran.append  # type: ignore[method-assign]
                box = app.query_one("#ask-box")
                seen = []

                def look() -> None:
                    enter = [e for e in keys_text(app).split("  ") if e[0] == "↵"]
                    seen.append((enter, str(box.border_subtitle)))

                look()
                await pilot.press("tab", "tab")
                await pilot.pause()
                assert app.focused is app.query_one("#sources")
                look()
                await click(app, pilot, "#keys", "↵ open")
                # The words stay right when the window draws them behind F1.
                await pilot.press("f1")
                await pilot.pause()
                await pilot.resize_terminal(130, 30)
                await pilot.pause()
                look()
                await pilot.press("escape")
                await pilot.pause()
                await pilot.press("escape")
                await pilot.pause()
                look()
                return seen, ran

        away = (["↵ open"], "")
        asks = (["↵ ask"], "↵ send")
        assert run(body()) == ([asks, away, away, asks], ["open_source"])

    def test_the_box_names_the_key_that_stops_from_the_sources(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                app.query_one("#sources").focus()
                await pilot.pause()
                app._answers(True)
                running = str(app.query_one("#ask-box").border_subtitle)
                app._answers(False)
                return running, str(app.query_one("#ask-box").border_subtitle)

        assert run(body()) == ("esc stop", "")


class TestTheCopyOfAReply:
    """``/copy`` copies the last answer, and the line below a reply copies that one."""

    @staticmethod
    async def copies(app: ChatApp, pilot, *lines: str) -> list[str]:
        copied: list[str] = []
        app.copy_to_clipboard = copied.append  # type: ignore[method-assign]
        field = app.query_one("#question", QuestionField)
        for line in lines:
            field.value = line
            await pilot.press("enter")
            await pilot.pause()
        return copied

    def test_the_command_copies_the_last_answer(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(100, 30)) as pilot:
                nothing = await self.copies(app, pilot, "/copy")
                assert nothing == []
                await ask(app, pilot, "why?", 1)
                copied = await self.copies(app, pilot, "/copy")
                [notice] = [n for n in app._notifications if "Copied" in n.message]
                return copied, notices(app), notice.timeout

        copied, said, seconds = run(body())
        assert "There is no answer yet. Ask a question first." in said
        assert [text.splitlines()[0] for text in copied] == ["# why?"]
        assert "Copied the answer" in said
        assert seconds == 2.0

    def test_a_click_below_a_reply_copies_that_reply(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(100, 60)) as pilot:
                await ask(app, pilot, "why?", 1)
                await ask(app, pilot, "and then?", 2)
                await pilot.pause()
                copied = await self.copies(app, pilot)
                first, second = app.query(".copy")
                for line in (second, first):
                    at = (line.region.x + 1, line.region.y)
                    app.post_message(mouse(events.MouseDown, *at, 1))
                    app.post_message(mouse(events.MouseUp, *at, 1))
                    await pilot.pause()
                    await pilot.pause()
                field = app.query_one("#question", QuestionField)
                return copied, str(first.content), field.has_focus

        copied, text, focus = run(body())
        assert [each.splitlines()[0] for each in copied] == ["# and then?", "# why?"]
        assert text == "copy answer"
        assert focus

    def test_a_kept_reply_has_a_copy_and_a_new_chat_starts_again(
        self, tmp_path
    ) -> None:
        async def body():
            session = Session()
            store = kept_store(tmp_path, session, "boot")
            app = ChatApp(session, resumed=store.load("boot"))
            async with app.run_test(size=(100, 40)) as pilot:
                await _until(lambda: len(replies(app)) == 1)
                await pilot.pause()
                copied = await self.copies(app, pilot)
                await click(app, pilot, ".copy", "copy answer")
                await self.copies(app, pilot, "/new")
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                again = await self.copies(app, pilot)
                await click(app, pilot, ".copy", "copy answer")
                return copied, again

        kept, new = run(body())
        assert kept == ["About boot."]
        assert [text.splitlines()[0] for text in new] == ["# why?"]

    @pytest.mark.parametrize(
        ("spare", "rows"),
        [
            pytest.param(0, [("usage", 0, 0), ("copy", 0, 49)], id="fits"),
            pytest.param(-1, [("usage", 0, 0), ("copy", 1, 0)], id="one cell short"),
        ],
    )
    def test_the_usage_and_the_copy_share_a_line_while_they_fit(
        self, spare, rows
    ) -> None:
        async def body():
            app = ChatApp(Session())
            # The line is 60 cells wide, the copy 11, and a gap of 2 parts them.
            async with app.run_test(size=(69, 30)) as pilot:
                usage = "u" * (60 - 11 - 2 - spare)
                await app._show_usage(usage, "# why?")
                await pilot.pause()
                line = app.query_one(".usage-line")
                assert line.size.width == 60
                placed = [
                    (
                        "copy" if each.has_class("copy") else "usage",
                        each.region.y - line.region.y,
                        each.region.x - line.region.x,
                    )
                    for each in line.children
                ]
                heights = [each.region.height for each in line.children]
                return placed, heights, line.size.height

        placed, heights, height = run(body())
        assert placed == rows
        assert heights == [1, 1]
        assert height == 1 + rows[1][1]

    def test_a_wider_window_puts_them_on_one_line_again(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(60, 30)) as pilot:
                await app._show_usage("u" * 45, "# why?")
                seen = []
                for width in (60, 90, 60):
                    await pilot.resize_terminal(width, 30)
                    await pilot.pause()
                    line, copy = app.query_one(".usage-line"), app.query_one(".copy")
                    seen.append((line.size.height, copy.region.y - line.region.y))
                return seen

        assert run(body()) == [(2, 1), (1, 0), (2, 1)]


class TestTheNormalModeAndAClick:
    def test_a_click_in_the_picker_starts_it_and_the_query_reads_its_keys(self) -> None:
        async def body():
            app = vim_picker(numbered(6))
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.click("#results-list", offset=(6, 3))
                await pilot.press("j")
                await pilot.pause()
                field = app.query_one(Input)
                return app.modes.normal, field.has_focus, highlighted(app), field.value

        assert run(body()) == (True, True, 3, "")


class TestWhereTabGoes:
    """Tab goes from box to box in the order that the list of F1 names."""

    @pytest.mark.parametrize("width", [80, 140])
    def test_it_goes_as_the_list_of_the_keys_says(self, width) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(width, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                seen = []
                for _ in range(3):
                    await pilot.press("tab")
                    await pilot.pause()
                    assert app.focused is not None
                    seen.append(app.focused.id)
                texts = [does for rows in app.key_help().values() for _, does in rows]
                assert (
                    "go to the replies, then to the sources, then back to the question"
                ) in texts
                return seen

        assert run(body()) == ["messages", "sources", "question"]

    def test_the_filters_come_between_while_they_show(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 40)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.press("ctrl+f")
                await pilot.pause()
                app.field.focus()
                await pilot.pause()
                seen = []
                while "question" not in seen:
                    await pilot.press("tab")
                    await pilot.pause()
                    assert app.focused is not None
                    seen.append(app.focused.id)
                return seen

        # The title of the filters has no name, and folds them.
        assert run(body()) == [
            "messages",
            None,
            "types",
            "labels",
            "sources",
            "question",
        ]

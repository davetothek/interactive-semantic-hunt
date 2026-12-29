"""Test the question field of the chat: its two sizes, its lines, and its keys."""

import asyncio
import time
from typing import Any

import pytest
from textual import events
from textual._ansi_sequences import ANSI_SEQUENCES_KEYS
from textual._xterm_parser import XTermParser
from textual.app import ComposeResult
from textual.constants import ESCAPE_DELAY
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import OptionList, Static

from ish.interfaces.places import Carried
from ish.interfaces.tui.chat import FIELD_ROWS, PANE_ROWS, ChatApp
from ish.interfaces.tui.frame import FRAME_CSS, Framed, ModalInput
from ish.interfaces.tui.question import QuestionField
from ish.interfaces.vocabulary import LARGE_BAR, LARGE_HELP, LARGE_KEY
from ish.settings import Settings
from tests.unit.interfaces.tui.fakes import Session, ask, lines, replies
from tests.unit.interfaces.tui.test_cursor import drive, terminal

# The fixture of the cursor tests, which pytest finds by its name here.
__all__ = ["terminal"]

STANDARD = Settings()
VIM = Settings(tui_keymap="vim")
SIZE = (80, 30)


def chat(settings: Settings = STANDARD, **options: Any) -> ChatApp:
    session = Session()
    session.settings = settings
    return ChatApp(session, **options)


def feed_all(data: str) -> list[events.Key]:
    """Return the keys that Textual reads in *data*, sent in one write."""
    parser = XTermParser()
    read = list(parser.feed(data))
    time.sleep(ESCAPE_DELAY)
    return [e for e in [*read, *parser.tick()] if isinstance(e, events.Key)]


def run(app: ChatApp, body, size: tuple[int, int] = SIZE) -> None:
    """Run *body* on *app*. The suite has no asyncio plugin."""

    async def whole() -> None:
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await body(pilot)

    asyncio.run(whole())


def question(app: ChatApp) -> QuestionField:
    return app.query_one("#question", QuestionField)


def rows_of(app: ChatApp, selector: str) -> int:
    return app.query_one(selector).region.height


def state(app: ChatApp) -> tuple[str, int, bool]:
    """Return what a change of the size keeps: the text, the cursor, the mode."""
    return question(app).value, question(app).cursor_position, app.modes.normal


def border(app: ChatApp) -> str:
    return str(app.query_one("#ask-box").border_subtitle)


def drawn(app: ChatApp, row: int = 0) -> str:
    return question(app).render_line(row).text.rstrip()


class TestTheSizeOfTheField:
    def test_ctrl_g_makes_it_large_and_small_again(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            assert rows_of(app, "#ask-box") == FIELD_ROWS
            assert rows_of(app, "#question") == 1
            await pilot.press(LARGE_KEY)
            await pilot.pause()
            # 40 % of 30 rows, with the border.
            assert rows_of(app, "#ask-box") == 12
            assert rows_of(app, "#question") == 10
            await pilot.press(LARGE_KEY)
            await pilot.pause()
            assert rows_of(app, "#ask-box") == FIELD_ROWS

        run(app, body)

    @pytest.mark.parametrize("settings", [STANDARD, VIM])
    def test_the_text_the_cursor_and_the_mode_stay(self, settings) -> None:
        app = chat(settings)

        async def body(pilot) -> None:
            await pilot.press(*"one", "shift+enter", *"two")
            await pilot.press("escape" if app.modes.vim else "left")
            before = state(app)
            assert before == ("one\ntwo", 6, app.modes.vim)
            for _ in range(2):
                await pilot.press(LARGE_KEY)
                await pilot.pause()
                assert state(app) == before
                assert question(app).has_focus

        run(app, body)

    def test_it_stays_large_after_a_question(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            await pilot.press(LARGE_KEY)
            await ask(app, pilot, "why?", 1)
            await pilot.pause()
            assert question(app).value == ""
            assert rows_of(app, "#ask-box") == 12

        run(app, body)

    def test_it_follows_the_height_of_the_window(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            await pilot.press(LARGE_KEY)
            await pilot.resize_terminal(80, 50)
            await pilot.pause()
            assert rows_of(app, "#ask-box") == 20

        run(app, body)

    @pytest.mark.parametrize("width", [80, 140])
    @pytest.mark.parametrize("grown", [False, True])
    @pytest.mark.parametrize("height", [14, 16, 20, 24, 40, 60])
    def test_the_answer_keeps_three_rows_of_text(self, width, grown, height) -> None:
        """A tall list of sources took two thirds of what a large field left."""
        app = chat(carried=Carried(grown=grown, stack_percent=80))

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            await pilot.press(LARGE_KEY)
            await pilot.pause()
            assert app.query_one("#messages").size.height >= 3
            assert app.query_one("#sources").size.height >= 1
            assert app.query_one("#keys").region.bottom == height

        run(app, body, size=(width, height))

    @pytest.mark.parametrize("width", [80, 140])
    @pytest.mark.parametrize("grown", [False, True])
    @pytest.mark.parametrize("height", [16, 20, 24, 30, 40, 60])
    def test_the_answer_keeps_them_beside_the_open_commands(
        self, width, grown, height
    ) -> None:
        """The list of the commands took all rows of the answer at 80x24."""
        app = chat(carried=Carried(grown=grown, stack_percent=80, large=True))

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            await pilot.pause()
            before = rows_of(app, "#ask-box")
            await pilot.press("slash")
            await pilot.pause()
            assert app.query_one("#slash").size.height >= 1
            assert app.query_one("#messages").size.height >= 3
            assert app.query_one("#sources").size.height >= 1
            assert app.query_one("#keys").region.bottom == height
            await pilot.press("escape")
            await pilot.pause()
            assert not app.query_one("#slash").display
            assert rows_of(app, "#ask-box") == before

        run(app, body, size=(width, height))

    @pytest.mark.parametrize("height", [12, 14])
    def test_the_open_commands_keep_the_key_bar_in_a_short_window(self, height) -> None:
        app = chat(carried=Carried(large=True))

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            await pilot.press("slash")
            await pilot.pause()
            assert app.query_one("#slash").size.height >= 1
            assert rows_of(app, "#side") >= 3
            assert app.query_one("#keys").region.bottom == height

        run(app, body, size=(80, height))

    def test_the_commands_over_a_small_field_leave_the_sources_their_rows(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            for count in range(3):
                await ask(app, pilot, f"question {count}?", count + 1)
            await pilot.pause()
            before = rows_of(app, "#sources")
            assert before > 1
            await pilot.press("slash")
            await pilot.resize_terminal(81, 20)
            await pilot.pause()
            assert rows_of(app, "#slash") == 10
            assert rows_of(app, "#sources") == before

        run(app, body, size=(80, 20))

    @pytest.mark.parametrize("height", [24, 40])
    def test_a_large_field_takes_the_rows_that_the_commands_leave(self, height) -> None:
        """A shorter list gives its rows back, and a small field gives none."""
        app = chat()

        async def body(pilot) -> None:
            await pilot.press("slash")
            await pilot.pause()
            assert rows_of(app, "#slash") == 10
            assert rows_of(app, "#ask-box") == FIELD_ROWS
            await pilot.press(LARGE_KEY)
            await pilot.pause()
            assert rows_of(app, "#slash") == 10
            assert rows_of(app, "#ask-box") == {24: 4, 40: 16}[height]
            await pilot.press(*"quit")
            await pilot.pause()
            assert rows_of(app, "#slash") == 3
            assert rows_of(app, "#ask-box") == {24: 9, 40: 16}[height]

        run(app, body, size=(80, height))

    def test_a_tall_list_of_sources_leaves_the_source_its_rows(self) -> None:
        carried = Carried(grown=True, stack_percent=80, list_lines=40, large=True)
        app = chat(carried=carried)

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            await pilot.pause()
            assert rows_of(app, "#preview") == PANE_ROWS

        run(app, body)

    def test_a_short_window_has_no_room_for_a_large_one(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            await pilot.press(LARGE_KEY)
            await pilot.pause()
            assert rows_of(app, "#ask-box") == FIELD_ROWS
            assert not app.query_one("#ask-box").has_class("large")

        run(app, body, size=(80, 12))

    def test_the_end_of_the_chat_stays_in_view(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            for count in range(4):
                await ask(app, pilot, f"question {count}?", count + 1)
            messages = app.query_one("#messages", VerticalScroll)
            for _ in range(2):
                await pilot.press(LARGE_KEY)
                await pilot.pause()
                await pilot.pause()
                assert messages.max_scroll_y > 0
                assert messages.scroll_y == messages.max_scroll_y

        run(app, body)

    def test_the_next_chat_of_the_window_gets_the_size(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            await pilot.press(LARGE_KEY)
            opened: Any = type("Opened", (), {"place": app.place})
            assert app.carry(opened).large
            await pilot.press(LARGE_KEY)
            assert not app.carry(opened).large

        run(app, body)

        carried = chat(carried=Carried(large=True))

        async def second(pilot) -> None:
            assert rows_of(carried, "#ask-box") == 12

        run(carried, second)

    @pytest.mark.parametrize("settings", [STANDARD, VIM])
    def test_the_key_bar_and_f1_name_the_key(self, settings) -> None:
        app = chat(settings)

        async def body(pilot) -> None:
            await pilot.press("escape")
            await pilot.pause()
            assert f"^g {LARGE_BAR}" in str(app.query_one("#keys", Static).content)
            await pilot.press("f1")
            await pilot.pause()
            listed = str(app.screen.query_one("#key-list", Static).content)
            assert LARGE_KEY in listed
            assert LARGE_HELP in listed

        run(app, body, size=(160, 30))


class TestANewLine:
    @pytest.mark.parametrize("large", [False, True])
    @pytest.mark.parametrize("key", ["shift+enter", "alt+enter"])
    def test_a_key_writes_one_and_enter_sends_all(self, large, key) -> None:
        app = chat(carried=Carried(large=large))

        async def body(pilot) -> None:
            await pilot.press(*"ab", key, *"cd", "left", key)
            assert state(app) == ("ab\nc\nd", 5, False)
            await pilot.press("enter")
            await pilot.pause()
            assert question(app).value == ""
            assert lines(app, ".question")[0] == "ab\nc\nd"

        run(app, body)

    def test_alt_enter_of_a_terminal_with_no_keyboard_protocol_writes_one(
        self, monkeypatch
    ) -> None:
        monkeypatch.delitem(ANSI_SEQUENCES_KEYS, "\x1b\r", raising=False)
        app = chat()

        async def body(pilot) -> None:
            sent = [e.key for e in feed_all("\x1b\r")]
            await pilot.press(*"ab", *sent, *"cd")
            assert state(app) == ("ab\ncd", 5, False)
            assert not app.answering

        run(app, body)

    @pytest.mark.parametrize("large", [False, True])
    def test_a_backslash_at_the_end_of_the_line_and_enter_write_one(
        self, large
    ) -> None:
        app = chat(carried=Carried(large=large))

        async def body(pilot) -> None:
            await pilot.press(*"ab", "backslash", "enter", *"cd")
            assert state(app) == ("ab\ncd", 5, False)
            # The end of a line that is not the last one counts too.
            question(app).value = "ab\\\ncd"
            question(app).cursor_position = 3
            await pilot.press("enter")
            assert state(app) == ("ab\n\ncd", 3, False)
            assert not app.answering

        run(app, body)

    def test_a_backslash_elsewhere_goes_with_the_question(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            question(app).value = "a\\b"
            question(app).cursor_position = 2
            await pilot.press("enter")
            await pilot.pause()
            assert lines(app, ".question")[0] == "a\\b"

        run(app, body)

    def test_the_normal_mode_of_vim_writes_none(self) -> None:
        app = chat(VIM)

        async def body(pilot) -> None:
            await pilot.press("a", "backslash", "escape", "alt+enter", "shift+enter")
            assert state(app) == ("a\\", 1, True)
            await pilot.press("enter")
            await pilot.pause()
            assert lines(app, ".question")[0] == "a\\"

        run(app, body)

    def test_enter_of_the_normal_mode_at_the_end_of_the_line_sends(self) -> None:
        app = chat(VIM)

        async def body(pilot) -> None:
            await pilot.press("a", "backslash", "escape")
            # A click can put the cursor after the last character.
            question(app).cursor_position = 2
            await pilot.press("enter")
            await pilot.pause()
            assert lines(app, ".question")[0] == "a\\"

        run(app, body)

    def test_an_edit_gives_the_lines_back(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            await ask(app, pilot, "one\ntwo", 1)
            await ask(app, pilot, "/edit", 1)
            assert app.editing
            assert state(app) == ("one\ntwo", 7, False)
            await ask(app, pilot, "one\nthree", 1)
            assert len(replies(app)) == 1

        run(app, body)


class TestMovingBetweenLines:
    def test_up_and_down_move_by_line_and_stop_at_the_ends(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            field = question(app)
            field.value = "one\ntwo\nthree"
            field.cursor_position = 5
            seen = []
            for key in ("up", "up", "down", "down", "down"):
                await pilot.press(key)
                seen.append(field.cursor_position)
            assert seen == [1, 1, 5, 9, 9]
            await pilot.press("shift+down")
            assert field.selected_text == "hree"
            await pilot.press("up", "up", "shift+up")
            assert field.selected_text == "one"

        run(app, body)

    def test_up_and_down_move_the_open_list_of_the_commands_first(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            await pilot.press("slash", "down")
            await pilot.pause()
            assert app.query_one("#slash", OptionList).highlighted == 1
            assert state(app) == ("/", 1, False)

        run(app, body)

    def test_a_large_field_moves_by_the_rows_that_it_wraps(self) -> None:
        app = chat(carried=Carried(large=True))

        async def body(pilot) -> None:
            field = question(app)
            field.value = "word " * 30
            field.cursor_position = 0
            await pilot.pause()
            await pilot.press("down")
            assert 0 < field.cursor_position < 80
            assert drawn(app, 1).startswith("word")

        run(app, body)

    @pytest.mark.parametrize("large", [False, True])
    def test_the_arrows_of_the_normal_mode_stop_on_a_character(self, large) -> None:
        """As j and k do. The arrows left the cursor after a shorter line."""
        app = chat(VIM, carried=Carried(large=large))

        async def body(pilot) -> None:
            field = question(app)
            # The last character of the second line has a combining mark.
            field.value = "abcdef\nabe\u0301\nabcdef\n"
            field.cursor_position = 5
            await pilot.press("escape")
            seen = []
            for key in ("down", "down", "down", "up", "up", "up"):
                await pilot.press(key)
                seen.append(field.cursor_location)
            assert seen == [(1, 2), (2, 4), (3, 0), (2, 4), (1, 2), (0, 4)]
            # The insert mode goes on to the end of a shorter line.
            await pilot.press("i", "down")
            assert field.cursor_location == (1, 4)

        run(app, body)

    @pytest.mark.parametrize("large", [False, True])
    def test_a_page_of_the_normal_mode_stops_on_a_character(self, large) -> None:
        app = chat(VIM, carried=Carried(large=large))

        async def body(pilot) -> None:
            field = question(app)
            field.value = "ab\nabcdef\nab"
            field.cursor_position = 7
            await pilot.press("escape", "pagedown")
            assert field.cursor_location == (2, 1)
            field.cursor_position = 7
            await pilot.press("pageup")
            assert field.cursor_location == (0, 1)
            # The insert mode goes on to the end of a shorter line.
            field.cursor_position = 7
            await pilot.press("i", "pagedown")
            assert field.cursor_location == (2, 2)

        run(app, body)

    @pytest.mark.parametrize(("key", "selected"), [("f6", "two"), ("f7", "one\ntwo")])
    def test_the_normal_mode_selects_nothing(self, key, selected) -> None:
        app = chat(VIM)

        async def body(pilot) -> None:
            await pilot.press(*"one", "shift+enter", *"two", "escape", key)
            assert question(app).selected_text == ""
            assert state(app) == ("one\ntwo", 6, True)
            await pilot.press("i", key)
            assert question(app).selected_text == selected

        run(app, body)

    def test_the_help_says_that_j_and_k_move_by_line_first(self) -> None:
        app = chat(VIM)

        async def body(pilot) -> None:
            await pilot.press("escape", "f1")
            await pilot.pause()
            listed = str(app.screen.query_one("#key-list", Static).content)
            assert "by line in the question, then scroll the chat" in listed

        run(app, body)

    def test_j_k_dd_and_p_of_vim_act_on_lines(self) -> None:
        app = chat(VIM)

        async def body(pilot) -> None:
            question(app).value = "one\ntwo\nthree"
            question(app).cursor_position = 0
            await pilot.press("escape", "j")
            assert state(app) == ("one\ntwo\nthree", 4, True)
            await pilot.press("d", "d")
            assert state(app) == ("one\nthree", 4, True)
            await pilot.press("k", "p")
            assert state(app) == ("one\ntwo\nthree", 4, True)
            await pilot.press("u")
            assert state(app)[0] == "one\nthree"

        run(app, body)

    def test_the_field_keeps_its_lines_after_the_keymap_changes(self) -> None:
        """A change of the keymap on F2 keeps how many lines the field holds."""
        app = chat()

        async def body(pilot) -> None:
            app.take_option("tui_keymap", "vim")
            await pilot.press(*"one", "escape", "Y", "p")
            assert state(app) == ("one\none", 4, True)

        run(app, body)

    def test_a_small_field_names_the_line_it_shows(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            assert border(app) == "↵ send"
            await pilot.press(*"one", "shift+enter", *"two")
            await pilot.pause()
            assert drawn(app) == "two"
            assert border(app) == "line 2 of 2 · ↵ send"
            await pilot.press("up")
            await pilot.pause()
            assert drawn(app) == "one"
            assert border(app) == "line 1 of 2 · ↵ send"
            await pilot.press(LARGE_KEY)
            await pilot.pause()
            assert (drawn(app), drawn(app, 1)) == ("one", "two")
            assert border(app) == "↵ send"

        run(app, body)

    def test_the_wheel_keeps_a_small_field_on_the_line_of_the_cursor(self) -> None:
        """The view moved, and the border named a line that did not show."""
        app = chat(VIM)

        async def wheel(pilot, *kinds) -> tuple[int, int]:
            await pilot._post_mouse_events([*kinds], "#question")
            await pilot.pause()
            return question(app).scroll_offset

        async def body(pilot) -> None:
            field = question(app)
            app.write_field("one\ntwo\n" + "word " * 30 + "end")
            await pilot.pause()
            before = field.scroll_offset
            assert before.x > 0
            for kind in (events.MouseScrollUp, events.MouseScrollLeft):
                assert await wheel(pilot, kind) == before
            assert drawn(app).endswith("end")
            assert border(app) == "line 3 of 3 · ↵ send"
            assert app.shows_beam()

        run(app, body)

    def test_the_wheel_scrolls_a_large_field(self) -> None:
        app = chat(carried=Carried(large=True))

        async def body(pilot) -> None:
            app.write_field("\n".join(f"line {n}" for n in range(40)))
            await pilot.pause()
            top = question(app).scroll_offset.y
            await pilot._post_mouse_events([events.MouseScrollUp], "#question")
            await pilot.pause()
            assert question(app).scroll_offset.y < top

        run(app, body)


class TestTheTextOfTheField:
    @pytest.mark.parametrize("settings", [STANDARD, VIM])
    @pytest.mark.parametrize("end", ["\n", "\r", "\r\n\r\n", "\n\u2028"])
    @pytest.mark.parametrize("key", ["", "ctrl+v"])
    def test_a_small_field_shows_a_paste_that_ends_its_line(
        self, settings, end, key
    ) -> None:
        """A copy of a whole line ends with a line break, and the field looked empty."""
        app = chat(settings)

        async def body(pilot) -> None:
            if key:
                app.copy_to_clipboard(f"what does it do?{end}")
                await pilot.press(key)
            else:
                question(app).post_message(events.Paste(f"what does it do?{end}"))
            await pilot.pause()
            assert state(app) == ("what does it do?", 16, False)
            assert drawn(app) == "what does it do?"
            assert border(app) == "↵ send"

        run(app, body)

    @pytest.mark.parametrize("settings", [STANDARD, VIM])
    def test_enter_right_after_ctrl_v_sends_the_pasted_text(self, settings) -> None:
        """Enter overtook the paste, and the pasted text was lost."""
        app = chat(settings)

        async def body(pilot) -> None:
            app.write_field("explain ")
            app.copy_to_clipboard("clip\n")
            app.post_message(events.Key("ctrl+v", None))
            app.post_message(events.Key("enter", "\r"))
            for _ in range(200):
                if app.session.asked:
                    break
                await asyncio.sleep(0.02)
            assert [text for text, _ in app.session.asked] == ["explain clip"]
            assert question(app).value == ""

        run(app, body)

    def test_ctrl_v_right_after_escape_pastes_nothing(self) -> None:
        """The field reads ctrl+v before the window starts the normal mode."""
        app = chat(VIM)

        async def body(pilot) -> None:
            app.write_field("keep")
            app.copy_to_clipboard("clip")
            app.post_message(events.Key("escape", None))
            app.post_message(events.Key("ctrl+v", None))
            await pilot.pause()
            await pilot.pause()
            assert state(app) == ("keep", 3, True)

        run(app, body)

    def test_a_pasted_command_with_a_line_break_lists_its_values(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            question(app).post_message(events.Paste("/type co\n"))
            await pilot.pause()
            assert app.query_one("#slash").display

        run(app, body)

    def test_a_paste_keeps_its_lines(self) -> None:
        """A terminal sends a line break of a paste as a carriage return."""
        app = chat()

        async def body(pilot) -> None:
            await pilot.press("a")
            question(app).post_message(events.Paste("b\rc\r\n\r\nd\n"))
            await pilot.pause()
            assert state(app) == ("ab\nc\n\nd", 7, False)

        run(app, body)

    def test_a_write_keeps_the_cursor_and_the_view(self) -> None:
        """An edit of the normal mode writes the text again, and the view jumped."""
        app = chat(VIM, carried=Carried(large=True))

        async def body(pilot) -> None:
            field = question(app)
            app.write_field("\n".join(f"line {n}" for n in range(40)))
            await pilot.pause()
            await pilot.press("escape", *"6k")
            await pilot.pause()
            top = field.scroll_offset.y
            assert top > 0
            await pilot.press("x")
            await pilot.pause()
            assert field.scroll_offset.y == top
            assert field.cursor_location[0] == 33
            field.value = "short"
            assert field.cursor_position == 5
            field.cursor_position = -1
            assert field.cursor_position == 0

        run(app, body)

    @pytest.mark.parametrize("settings", [STANDARD, VIM])
    def test_the_cursor_stays_in_view_in_both_sizes(self, settings) -> None:
        app = chat(settings)

        async def body(pilot) -> None:
            field = question(app)
            app.write_field("word " * 200 + "end")
            for _ in range(3):
                await pilot.pause()
                await pilot.pause()
                shown = "".join(field.render_line(y).text for y in range(field.size[1]))
                assert "end" in shown
                await pilot.press(LARGE_KEY)

        run(app, body)

    @pytest.mark.parametrize("large", [False, True])
    def test_a_resize_of_the_terminal_keeps_the_cursor_in_view(self, large) -> None:
        app = chat(carried=Carried(large=large))

        async def body(pilot) -> None:
            app.write_field("one\n" * 30 + "word " * 14 + "end")
            await pilot.pause()
            await pilot.resize_terminal(60, 20)
            await pilot.pause()
            await pilot.pause()
            field = question(app)
            shown = [field.render_line(y).text for y in range(field.size.height)]
            assert "end" in "".join(shown)

        run(app, body)

    def test_words_move_and_delete_as_in_the_query_field(self) -> None:
        """The two fields give one place for each key that goes by word."""
        text = "what is foo.bar(x)?  done"
        keys = ("ctrl+left", "ctrl+left", "ctrl+w", "home", "ctrl+right", "ctrl+right")
        seen: dict[str, list[tuple[str, int]]] = {}

        class Both(Framed[None]):
            CSS = FRAME_CSS
            FIELD = "#line"

            def compose(self) -> ComposeResult:
                yield Horizontal(ModalInput(id="line"), classes="field")
                yield Horizontal(QuestionField(placeholder="", id="many"))

        async def body() -> None:
            from pathlib import Path

            app = Both(STANDARD, Path("."))
            async with app.run_test(size=SIZE) as pilot:
                for name in ("line", "many"):
                    field: Any = app.query_one(f"#{name}")
                    field.focus()
                    field.value = text
                    field.cursor_position = len(text)
                    seen[name] = []
                    for key in keys:
                        await pilot.press(key)
                        seen[name].append((field.value, field.cursor_position))

        asyncio.run(body())
        assert seen["line"] == seen["many"]
        assert seen["many"][2][0] != text

    def test_a_key_by_word_goes_on_to_the_next_line(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            field = question(app)
            field.value = "one\ntwo"
            field.cursor_position = 4
            await pilot.press("ctrl+left")
            assert field.cursor_position == 3
            await pilot.press("ctrl+right")
            assert field.cursor_position == 4
            await pilot.press("ctrl+right")
            assert field.cursor_position == 7

        run(app, body)

    def test_ctrl_x_cuts_the_selected_text_alone(self) -> None:
        app = chat()

        async def body(pilot) -> None:
            await pilot.press(*"keep", "ctrl+x")
            assert question(app).value == "keep"
            await pilot.press("shift+left", "ctrl+x")
            assert question(app).value == "kee"
            assert app.clipboard == "p"
            await pilot.press("ctrl+shift+a", "ctrl+x")
            assert question(app).value == ""

        run(app, body)

    @pytest.mark.parametrize("key", ["alt+delete", "alt+backspace"])
    def test_the_normal_mode_deletes_no_word_with_alt(self, key) -> None:
        app = chat(VIM)

        async def body(pilot) -> None:
            await pilot.press(*"one two three", "escape", "b")
            await pilot.press(key)
            assert state(app) == ("one two three", 8, True)
            await pilot.press("i", key)
            assert question(app).value != "one two three"

        run(app, body)


class TestTheLookOfTheField:
    def test_the_cursor_marks_its_own_cell_alone(self) -> None:
        """Textual can mark the line of the cursor, and the bracket that matches."""
        app = chat()

        async def body(pilot) -> None:
            await pilot.press(*"f(x)", "left")
            field = question(app)
            field.cursor_blink = False
            await pilot.pause()
            cells = [
                (character, segment.style)
                for segment in field.render_lines(field.size.region)[0]
                for character in segment.text
            ]
            text = "".join(character for character, _style in cells)
            assert text.startswith("f(x)")
            plain = cells[0][1]
            others = {n for n, (_c, style) in enumerate(cells) if style != plain}
            assert others == {3}
            box = app.query_one("#ask-box")
            assert plain.bgcolor.triplet == box.background_colors[1].rich_color.triplet

        run(app, body)

    @pytest.mark.parametrize(
        "theme", ["ish-paper", "ish-ink", "textual-light", "ansi-dark"]
    )
    def test_the_colors_are_those_of_the_query_field(self, theme) -> None:
        class Both(ChatApp):
            def compose(self) -> ComposeResult:
                yield from super().compose()
                yield Horizontal(ModalInput(id="line"), classes="field")

        session = Session()
        app = Both(session, theme=theme)

        async def body(pilot) -> None:
            many, line = question(app), app.query_one("#line", ModalInput)
            line.focus()
            await pilot.pause()
            styles = [line.rich_style]
            many.focus()
            await pilot.pause()
            styles.append(many.rich_style)
            assert styles[0] == styles[1]
            for part in ("cursor", "placeholder", "selection"):
                one = line.get_component_rich_style(f"input--{part}")
                other = many.get_component_rich_style(f"text-area--{part}")
                assert one == other, part

        run(app, body)

    def test_the_block_goes_and_comes_with_the_mode(self) -> None:
        """The field keeps the lines that it drew, so a new mode drops them."""
        app = chat(VIM)

        async def body(pilot) -> None:
            await pilot.press(*"abc")
            field = question(app)
            field.cursor_blink = False

            def backgrounds() -> int:
                cells = field.render_lines(field.size.region)[0]
                return len({s.style.bgcolor for s in cells if s.style is not None})

            assert backgrounds() == 1
            await pilot.press("escape")
            await pilot.pause()
            assert backgrounds() == 2
            await pilot.press("i")
            await pilot.pause()
            assert backgrounds() == 1

        run(app, body)

    def test_the_beam_stands_in_the_row_of_the_cursor(self, terminal) -> None:
        app = chat(VIM, carried=Carried(large=True))

        async def body(pilot) -> None:
            left, top, _width, _height = question(app).content_region
            await pilot.press(*"日本", "shift+enter", "tab", *"ab")
            question(app).value = "日本\nab"
            question(app).cursor_position = 5
            await pilot.pause()
            assert terminal.beam == (left + 2, top + 1)
            await pilot.press("up")
            await pilot.pause()
            assert terminal.beam == (left + 2, top)
            await pilot.press(LARGE_KEY)
            await pilot.pause()
            await pilot.pause()
            assert terminal.beam == tuple(question(app).content_region.offset + (2, 0))

        drive(app, body)

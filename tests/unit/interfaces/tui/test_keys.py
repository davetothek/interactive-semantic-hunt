"""Test each key of the two keymaps in the picker and the chat, through the pilot.

Under ``tui_keymap = "vim"`` Esc leaves the query or the question for a
normal mode, where a letter is a command and no key edits the field.
Under ``standard`` ctrl+j and ctrl+k move, so ctrl+k does not delete
to the end of the field.
"""

import asyncio
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest
from textual import events
from textual._ansi_sequences import ANSI_SEQUENCES_KEYS
from textual._xterm_parser import XTermParser
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Input, OptionList, SelectionList, Static

from ish.application.progress import EMBED, WAIT, Progress
from ish.domain.chunk import Chunk
from ish.interfaces.python.session import Reach
from ish.interfaces.tui.app import AskThis, IshApp, ResultList
from ish.interfaces.tui.chat import QUIT_KEY_SECONDS, ChatApp
from ish.interfaces.tui.question import QuestionField
from ish.interfaces.tui.source import Source
from ish.interfaces.tui.theme import number_colors
from ish.settings import Settings
from tests.unit.interfaces.tui.fakes import (
    Editor,
    FakeSession,
    Session,
    _idle,
    _ready,
    _until,
    ask,
    chunk,
    empty_text,
    lines,
    status_text,
    two_files,
)

VIM = Settings(tui_keymap="vim")


def run(coro):
    """Run one async body. The suite has no asyncio plugin."""
    return asyncio.run(coro)


def vim_picker(chunks: Sequence[Chunk] | None = None) -> IshApp:
    return IshApp(FakeSession(chunks, settings=VIM), Path("."))


def numbered(count: int) -> list[Chunk]:
    return [chunk(f"sym{i}", line=i + 1) for i in range(count)]


def keys_text(app: IshApp | ChatApp) -> str:
    return str(app.query_one("#keys", Static).content)


def key_groups(app: IshApp | ChatApp) -> dict[str, list[str]]:
    """Return the keys of the open list of F1 under each heading."""
    text = str(app.screen.query_one("#key-list", Static).content)
    groups: dict[str, list[str]] = {}
    for block in text.split("\n\n"):
        heading, *rows = block.splitlines()
        groups[heading] = [row.split("  ")[0] for row in rows if row[0] != " "]
    return groups


def prompt_of(app: IshApp | ChatApp) -> str:
    return str(app.query_one("#prompt", Static).content)


def highlighted(app: IshApp) -> int | None:
    return app.query_one(ResultList).highlighted


async def normal(app: IshApp, pilot) -> None:
    """Wait for the index, and leave the query for the normal mode."""
    await _ready(app, pilot)
    await pilot.press("escape")
    await pilot.pause()


class TestTheVimKeysOfThePicker:
    def test_esc_goes_to_the_normal_mode_and_names_it(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                assert prompt_of(app) == "❯"
                assert "-- INSERT --" in status_text(app)
                assert keys_text(app).endswith("esc normal")
                await pilot.press("escape")
                await pilot.pause()
                assert app.modes.normal
                assert not app._exit
                assert prompt_of(app) == "❮"
                assert "-- NORMAL --" in status_text(app)
                assert keys_text(app).startswith(
                    "o open  yy copy  ^l ask  ? keys  j/k move"
                )
                assert app.query_one(Input).has_focus

        run(body())

    def test_a_letter_of_the_normal_mode_types_nothing(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("j", "x", "g", "z")
                await pilot.pause()
                return app.query_one(Input).value, highlighted(app), app._exit

        assert run(body()) == ("", 1, False)

    def test_j_k_gg_and_shift_g_move(self) -> None:
        app = vim_picker(numbered(6))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                seen = []
                for keys in (("j", "j"), ("k",), ("G",), ("g", "g")):
                    await pilot.press(*keys)
                    await pilot.pause()
                    seen.append(highlighted(app))
                return seen

        assert run(body()) == [2, 1, 5, 0]

    def test_ctrl_d_and_ctrl_u_move_half_a_page(self) -> None:
        app = vim_picker(numbered(40))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                half = app.query_one(ResultList).size.height // 2
                await pilot.press("ctrl+d")
                await pilot.pause()
                down = highlighted(app)
                await pilot.press("ctrl+u")
                await pilot.pause()
                return half, down, highlighted(app)

        half, down, up = run(body())
        assert half > 1
        assert (down, up) == (half, 0)

    def test_shift_j_and_k_scroll_the_preview(self, tmp_path: Path) -> None:
        source = tmp_path / "long.py"
        source.write_text("".join(f"line_{n} = {n}\n" for n in range(1, 201)))
        long = replace(chunk("long"), path=source, text="", start_line=1, end_line=150)
        app = vim_picker([long, replace(long, symbol="other")])

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                pane = app.query_one("#preview-pane", Static)
                half = pane.size.height // 2
                await pilot.press("J")
                await pilot.pause()
                down = pane.content
                assert isinstance(down, Source)
                # The view of a pane of 8 rows starts 4 rows down.
                assert down.plain(40)[0].startswith(f"{1 + half:>3}  line_{1 + half} ")
                await pilot.press("K", "K")
                await pilot.pause()
                up = pane.content
                # Another chunk starts its view at the top.
                await pilot.press("J", "i")
                app.query_one(Input).value = "other"
                await _until(lambda: str(pane.border_subtitle).endswith("other"))
                again = pane.content
                return half, down.top, up.top, again.top

        half, down, up, again = run(body())
        assert half > 1
        assert (down, up, again) == (half, 0, 0)

    def test_shift_j_stops_at_the_last_line(self, tmp_path: Path) -> None:
        source = tmp_path / "short.py"
        source.write_text("a = 1\nb = 2\n")
        app = vim_picker([replace(chunk("short"), path=source, text="", end_line=2)])

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("J", "J", "J")
                await pilot.pause()
                shown = app.query_one("#preview-pane", Static).content
                assert isinstance(shown, Source)
                return shown.top, shown.count

        top, count = run(body())
        assert top == count - 1

    def test_next_and_previous_file_of_a_flat_list(self) -> None:
        # mod.py, other.py, mod.py: a flat list shows mod.py twice.
        app = vim_picker(two_files())

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                seen = []
                for keys in (("]", "f"), ("]", "f"), ("]", "f"), ("[", "f")):
                    await pilot.press(*keys)
                    await pilot.pause()
                    seen.append(app._highlighted_result())
                return seen

        assert run(body()) == [1, 2, 2, 1]

    def test_previous_file_goes_to_the_first_result_of_its_run(self) -> None:
        chunks = [chunk("a", line=1), chunk("b", line=5)]
        chunks.append(replace(chunk("c"), path=Path("src/other.py")))
        app = vim_picker(chunks)

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("G", "[", "f")
                await pilot.pause()
                first = app._highlighted_result()
                await pilot.press("[", "f")
                await pilot.pause()
                return first, app._highlighted_result()

        assert run(body()) == (0, 0)

    def test_next_and_previous_file_of_a_grouped_list(self) -> None:
        app = vim_picker(two_files())

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("ctrl+g")
                await pilot.pause()
                # mod.py holds results 0 and 2, other.py result 1.
                seen = []
                for keys in (("]", "f"), ("]", "f"), ("[", "f")):
                    await pilot.press(*keys)
                    await pilot.pause()
                    seen.append(app._highlighted_result())
                return seen

        assert run(body()) == [1, 1, 0]

    def test_o_opens_the_highlighted_result(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("j", "o")
                await pilot.pause()

        run(body())
        assert app.return_value is not None
        assert app.return_value.chunk.symbol == "beta"

    def test_yy_copies_the_path_and_the_line(self) -> None:
        app = vim_picker()
        copied: list[str] = []
        app.copy_to_clipboard = copied.append  # type: ignore[method-assign]

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("j", "y", "y")
                await pilot.pause()
                return [n.message for n in app._notifications]

        said = run(body())
        assert copied == ["src/mod.py:5"]
        assert "Copied path:line" in said

    def test_a_copy_holds_no_control_character(self) -> None:
        """A paste can end in a terminal, which acts on an escape sequence."""
        named = replace(chunk("alpha"), path=Path("src/a\x1b[2Jb.py"))
        app = vim_picker([named])
        copied: list[str] = []
        app.copy_to_clipboard = copied.append  # type: ignore[method-assign]

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("y", "y")
                await pilot.pause()

        run(body())
        assert copied == [f"src/a[2Jb.py:{named.start_line}"]

    def test_yy_and_next_file_with_no_result_do_nothing(self) -> None:
        app = vim_picker([])
        copied: list[str] = []
        app.copy_to_clipboard = copied.append  # type: ignore[method-assign]

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("escape", "y", "y", "]", "f", "J")
                await pilot.pause()

        run(body())
        assert copied == []

    @pytest.mark.parametrize("key", ["i", "a", "/"])
    def test_a_key_goes_back_to_the_query(self, key: str) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press(key, "b")
                await pilot.pause()
                return app.modes.normal, app.query_one(Input).value

        assert run(body()) == (False, "b")

    @pytest.mark.parametrize("key", ["q", "escape"])
    def test_q_and_esc_of_the_normal_mode_quit(self, key: str) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press(key)
                await pilot.pause()

        run(body())
        assert app._exit
        assert app.return_value is None

    def test_enter_of_the_normal_mode_opens(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("enter")
                await pilot.pause()

        run(body())
        assert app.return_value is not None

    def test_question_mark_lists_the_keys_of_vim(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("?")
                await pilot.pause()
                shown = app.screen
                listed = str(shown.query_one("#key-list", Static).content)
                await pilot.press("x")
                await pilot.pause()
                return type(shown).__name__, listed, app.screen is shown

        name, listed, still = run(body())
        assert name == "KeysScreen"
        for key in ("yy", "]f, [f", "J, K", "f2", "ctrl+j, ctrl+k"):
            assert key in listed
        assert not still


class TestTheStandardKeysOfThePicker:
    def test_ctrl_j_and_ctrl_k_move_and_keep_the_query(self) -> None:
        app = IshApp(FakeSession(numbered(4)), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                field = app.query_one(Input)
                field.value = "sym"
                # A search writes its count and time on the box of the query.
                box = app.query_one("#search-box")
                await _until(lambda: "ms" in str(box.border_subtitle))
                # The field deletes to its end with ctrl+k. It keeps it here.
                field.cursor_position = 0
                await pilot.press("ctrl+j", "ctrl+j")
                await pilot.pause()
                down = highlighted(app)
                await pilot.press("ctrl+k")
                await pilot.pause()
                return down, highlighted(app), field.value

        assert run(body()) == (2, 1, "sym")

    def test_esc_quits_and_letters_type(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("j", "q")
                typed = app.query_one(Input).value
                assert keys_text(app).endswith("^g group  esc quit")
                assert "-- " not in status_text(app)
                await pilot.press("escape")
                await pilot.pause()
                return typed

        assert run(body()) == "jq"
        assert app._exit

    def test_f1_lists_the_keys_without_those_of_vim(self) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("f1")
                await pilot.pause()
                return str(app.screen.query_one("#key-list", Static).content)

        listed = run(body())
        assert "ctrl+j, ctrl+k" in listed
        assert "f2" in listed
        assert "yy" not in listed


class TestTheStartOptions:
    def test_the_preview_can_start_hidden(self) -> None:
        settings = Settings(tui_preview=False)
        app = IshApp(FakeSession(settings=settings), Path("."))

        async def body():
            async with app.run_test(size=(140, 24)) as pilot:
                await _ready(app, pilot)
                shown = app.query_one("#preview-pane").display
                bar = keys_text(app)
                await pilot.press("alt+p")
                await pilot.pause()
                return shown, bar, app.query_one("#preview-pane").display

        shown, bar, after = run(body())
        assert (shown, after) == (False, True)
        assert "alt+p preview" in bar

    @pytest.mark.parametrize(
        ("group", "width", "grouped"),
        [
            ("auto", 80, False),
            ("auto", 120, True),
            ("grouped", 80, True),
            ("flat", 120, False),
        ],
    )
    def test_the_list_starts_grouped_or_flat(self, group, width, grouped) -> None:
        settings = Settings(tui_group=group)
        app = IshApp(FakeSession(two_files(), settings=settings), Path("."))

        async def body():
            async with app.run_test(size=(width, 24)) as pilot:
                await _ready(app, pilot)
                return app.grouped

        assert run(body()) is grouped


def vim_session() -> Session:
    session = Session()
    session.settings = VIM
    return session


def sources_mark(app: ChatApp) -> int | None:
    return app.query_one("#sources", OptionList).highlighted


def notices(app: IshApp | ChatApp) -> list[str]:
    return [str(n.message) for n in app._notifications]


async def chat_normal(app: ChatApp, pilot) -> None:
    """Leave the question for the normal mode."""
    await pilot.press("escape")
    await pilot.pause()


class TestTheVimKeysOfTheChat:
    def test_esc_goes_to_the_normal_mode_and_names_it(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                status = app.query_one("#status").render().plain
                assert "-- INSERT --" in status
                await chat_normal(app, pilot)
                assert app.modes.normal
                assert not app._exit
                assert prompt_of(app) == "❮"
                assert "-- NORMAL --" in app.query_one("#status").render().plain
                assert keys_text(app).startswith(
                    "o open  ^y copy  ↵ ask  ? keys  ^l chats  ^s more sources"
                )
                await pilot.press("x", "w")
                assert app.query_one("#question", QuestionField).value == ""

        run(body())

    def test_j_k_gg_shift_g_and_half_pages_scroll_the_chat(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 20)) as pilot:
                for n in range(4):
                    await ask(app, pilot, f"question {n}?", n + 1)
                await pilot.pause()
                messages = app.query_one("#messages", VerticalScroll)
                assert messages.max_scroll_y > 4
                await chat_normal(app, pilot)
                seen = []
                for keys in (("g", "g"), ("j", "j"), ("k",), ("ctrl+d",)):
                    await pilot.press(*keys)
                    await pilot.pause()
                    seen.append(messages.scroll_y)
                half = max(1, messages.size.height // 2)
                await pilot.press("ctrl+u")
                await pilot.pause()
                seen.append(messages.scroll_y)
                await pilot.press("G")
                await pilot.pause()
                seen.append(messages.scroll_y == messages.max_scroll_y)
                return seen, half

        seen, half = run(body())
        assert seen == [0, 2, 1, 1 + half, 1, True]

    def test_a_count_scrolls_the_chat_that_many_lines(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 20)) as pilot:
                for n in range(4):
                    await ask(app, pilot, f"question {n}?", n + 1)
                messages = app.query_one("#messages", VerticalScroll)
                await chat_normal(app, pilot)
                seen = []
                for keys in ("gg", "4j", "3k"):
                    await pilot.press(*keys)
                    await pilot.pause()
                    seen.append(messages.scroll_y)
                return seen

        assert run(body()) == [0, 4, 1]

    def test_shift_j_k_and_the_reply_keys_mark_the_sources(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await chat_normal(app, pilot)
                # No source yet: the keys do nothing.
                await pilot.press("J", "]", "f")
                assert sources_mark(app) is None
                await pilot.press("i")
                await ask(app, pilot, "why?", 1)
                await ask(app, pilot, "and then?", 2)
                await chat_normal(app, pilot)
                # The rows: a question, its source, a question, its source.
                seen = [sources_mark(app)]
                for keys in (("K",), ("J",), ("[", "f"), ("]", "f"), ("]", "f")):
                    await pilot.press(*keys)
                    await pilot.pause()
                    seen.append(sources_mark(app))
                return seen

        assert run(body()) == [3, 1, 3, 1, 3, 3]

    def test_o_opens_the_marked_source(self) -> None:
        editor = Editor()

        async def body():
            app = ChatApp(
                vim_session(), environ={"EDITOR": "vi"}, run=editor, leave=nullcontext
            )
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await chat_normal(app, pilot)
                await pilot.press("o")
                await pilot.pause()

        run(body())
        assert editor.calls == [["vi", "+1", "docs/boot.md"]]

    def test_yy_copies_the_last_answer(self) -> None:
        copied: list[str] = []

        async def body():
            app = ChatApp(vim_session())
            app.copy_to_clipboard = copied.append  # type: ignore[method-assign]
            async with app.run_test(size=(80, 30)) as pilot:
                await chat_normal(app, pilot)
                await pilot.press("y", "y")
                await pilot.pause()
                before = [n.message for n in app._notifications]
                await pilot.press("i")
                await ask(app, pilot, "why?", 1)
                await chat_normal(app, pilot)
                await pilot.press("y", "y")
                await pilot.pause()
                return before, [n.message for n in app._notifications]

        before, after = run(body())
        assert "There is no answer yet. Ask a question first." in before
        # A full reply: the question as its heading, the answer, and the
        # list of its sources, with no whitespace at its end.
        assert len(copied) == 1
        assert copied[0].startswith("# why?\n\nThe watchdog resets the board. [^1]")
        assert "## Sources\n\n[^1]: boot.md:1-3" in copied[0]
        assert copied[0] == copied[0].rstrip()
        assert "Copied the answer" in after

    @pytest.mark.parametrize("key", ["i", "a", "/"])
    def test_a_key_goes_back_to_the_question(self, key: str) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await chat_normal(app, pilot)
                await pilot.press(key, "w")
                await pilot.pause()
                return app.modes.normal, app.query_one("#question", QuestionField).value

        assert run(body()) == (False, "w")

    def test_q_of_the_normal_mode_quits(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await chat_normal(app, pilot)
                await pilot.press("q")
                await pilot.pause()
                return app._exit

        assert run(body()) is True

    @pytest.mark.parametrize("away", ["#sources", "#types"])
    def test_esc_away_from_the_field_gives_a_working_normal_mode(
        self, away: str
    ) -> None:
        """Esc on a list gives the focus to the field, where the keys of Vim act."""

        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await ask(app, pilot, "and then?", 2)
                await chat_normal(app, pilot)
                await pilot.press("ctrl+f")
                app.query_one(away).focus()
                await pilot.press("escape")
                await pilot.pause()
                field = app.query_one("#question", QuestionField)
                assert (field.has_focus, app.modes.normal, app._exit) == (
                    True,
                    True,
                    False,
                )
                await pilot.press("K", "backspace", "x")
                await pilot.pause()
                marked = sources_mark(app)
                await pilot.press("escape")
                await pilot.pause()
                return marked, field.value, app._exit, notices(app)[-1]

        assert run(body()) == (1, "", False, "Press q to quit.")

    def test_esc_of_an_edit_cancels_it_and_goes_to_the_normal_mode(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                field = app.query_one("#question", QuestionField)
                field.value = "/edit"
                await pilot.press("enter")
                assert app.editing
                await pilot.press("escape")
                await pilot.pause()
                return app.editing, field.value, app.modes.normal, app._exit

        assert run(body()) == (False, "", True, False)

    def test_question_mark_lists_the_keys_of_the_chat(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await chat_normal(app, pilot)
                await pilot.press("?")
                await pilot.pause()
                return str(app.screen.query_one("#key-list", Static).content)

        listed = run(body())
        for key in ("yy", "J, K", "ctrl+s", "ctrl+l", "f2"):
            assert key in listed
        assert "cancel /edit" not in listed


class TestTheStandardKeysOfTheChat:
    def test_esc_cancels_an_edit_and_never_quits(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await pilot.press("escape")
                await pilot.pause()
                assert not app._exit
                assert not app.modes.normal
                # With no edit, the action of the edit does nothing.
                said = len(app._notifications)
                app.action_cancel_edit()
                assert len(app._notifications) == said
                await pilot.press("j")
                return app.query_one("#question", QuestionField).value

        assert run(body()) == "j"

    def test_ctrl_j_and_ctrl_k_mark_the_sources(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await ask(app, pilot, "and then?", 2)
                field = app.query_one("#question", QuestionField)
                field.value = "keep"
                field.cursor_position = 0
                await pilot.press("ctrl+k")
                up = sources_mark(app)
                await pilot.press("ctrl+j")
                return up, sources_mark(app), field.value

        assert run(body()) == (1, 3, "keep")

    def test_ctrl_l_lists_the_kept_chats(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await pilot.press("ctrl+l")
                await pilot.pause()
                return lines(app, ".question")

        assert run(body()) == ["No chat of this tree is kept."]

    def test_f1_lists_the_keys_without_those_of_vim(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await pilot.press("f1")
                await pilot.pause()
                return str(app.screen.query_one("#key-list", Static).content)

        listed = run(body())
        assert "cancel /edit" in listed
        assert "yy" not in listed

    def test_an_edit_of_the_first_question_names_the_chat(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                field = app.query_one("#question", QuestionField)
                field.value = "/edit"
                await pilot.press("enter")
                await ask(app, pilot, "what resets the board?", 1)
                first = status_text(app)
                await ask(app, pilot, "and then?", 2)
                field.value = "/edit"
                await pilot.press("enter")
                await ask(app, pilot, "and after that?", 2)
                return first, status_text(app)

        first, second = run(body())
        assert first.startswith("ish chat  tree  what resets the board?")
        assert second.startswith("ish chat  tree  what resets the board?")


class TestEscNeverQuitsTheChat:
    """Issue #374: a second Esc after the insert mode quit the chat and lost it.

    Esc is the key a person of Vim presses most. In the chat it never
    quits: with nothing to cancel, a notice names the key that quits.
    The picker still quits on Esc, as fzf does.
    """

    def clock(self) -> tuple[list[float], Callable[[], float]]:
        """Return a time that the test moves, and a clock that reads it."""
        now = [100.0]
        return now, lambda: now[0]

    def test_esc_esc_under_vim_names_q_and_q_quits(self) -> None:
        _now, clock = self.clock()

        async def body():
            app = ChatApp(vim_session(), clock=clock)
            async with app.run_test(size=(80, 30)) as pilot:
                await pilot.press("escape", "escape")
                await pilot.pause()
                assert (app.modes.normal, app._exit) == (True, False)
                assert notices(app) == ["Press q to quit."]
                await pilot.press("q")
                await pilot.pause()
                return app._exit

        assert run(body()) is True

    def test_esc_under_standard_names_ctrl_q_and_ctrl_q_quits(self) -> None:
        _now, clock = self.clock()

        async def body():
            app = ChatApp(Session(), clock=clock)
            async with app.run_test(size=(80, 30)) as pilot:
                await pilot.press("escape", "escape")
                await pilot.pause()
                assert (app.modes.normal, app._exit) == (False, False)
                assert notices(app) == ["Press ctrl+q to quit."]
                await pilot.press("ctrl+q")
                await pilot.pause()
                return app._exit

        assert run(body()) is True

    @pytest.mark.parametrize("settings", [Settings(), VIM])
    def test_the_notice_shows_once_while_it_shows(self, settings) -> None:
        now, clock = self.clock()

        async def body():
            session = Session()
            session.settings = settings
            app = ChatApp(session, clock=clock)
            async with app.run_test(size=(80, 30)) as pilot:
                await pilot.press("escape", "escape", "escape", "escape")
                await pilot.pause()
                first = len(notices(app))
                now[0] += QUIT_KEY_SECONDS
                await pilot.press("escape")
                await pilot.pause()
                return first, len(notices(app)), app._exit

        assert run(body()) == (1, 2, False)

    def test_esc_still_cancels_a_chord_and_closes_a_screen(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 30)) as pilot:
                await chat_normal(app, pilot)
                await pilot.press("g", "escape", "f1")
                await pilot.pause()
                assert type(app.screen).__name__ == "KeysScreen"
                await pilot.press("escape", "f2")
                await pilot.pause()
                assert type(app.screen).__name__ == "SettingsScreen"
                await pilot.press("escape")
                await pilot.pause()
                return type(app.screen).__name__, notices(app), app._exit

        assert run(body()) == ("Screen", [], False)

    @pytest.mark.parametrize(
        ("settings", "keys"), [(Settings(), ("escape",)), (VIM, ("escape", "escape"))]
    )
    def test_the_picker_still_quits_on_esc(self, settings, keys) -> None:
        app = IshApp(FakeSession(settings=settings), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press(*keys)
                await pilot.pause()

        run(body())
        assert app._exit
        assert app.return_value is None


class TestTheNormalModeEditsNothing:
    """The normal mode keeps the field as it is, and gives a key of the window on."""

    def test_an_editing_key_does_nothing(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                field = app.query_one(Input)
                await pilot.press("a", "b", "escape")
                keys = ("backspace", "delete", "left", "home", "ctrl+w", "ctrl+x")
                await pilot.press(*keys, "ctrl+v", "ctrl+a", "ctrl+e")
                await pilot.pause()
                return field.value, field.cursor_position, app._exit

        # Esc leaves the cursor on the last letter, and no key moves it on.
        assert run(body()) == ("ab", 1, False)

    def test_a_key_with_alt_deletes_no_word(self) -> None:
        """alt+backspace is a key of the field, and no key of the window."""
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                field = app.query_one(Input)
                await pilot.press(*"one two", "escape", "0")
                await pilot.press("alt+backspace", "alt+delete")
                return field.value, field.cursor_position

        assert run(body()) == ("one two", 0)

    def test_a_paste_types_only_in_the_insert_mode(self) -> None:
        from textual import events

        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                field = app.query_one(Input)
                field.post_message(events.Paste("ab"))
                await pilot.pause()
                await pilot.press("escape")
                field.post_message(events.Paste("cd"))
                await pilot.pause()
                return field.value

        assert run(body()) == "ab"

    def test_a_key_of_the_window_goes_on(self) -> None:
        app = vim_picker(two_files())

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("down", "ctrl+g")
                await pilot.pause()
                return highlighted(app), app.grouped

        # Grouped, the second result sits below the heading of its own file.
        assert run(body()) == (5, True)

    def test_esc_cancels_a_chord_and_quits_nothing(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("g", "escape")
                await pilot.pause()
                quit_first = app._exit
                await pilot.press("escape")
                await pilot.pause()
                return quit_first, app._exit

        assert run(body()) == (False, True)

    def test_a_key_after_an_unfinished_chord_acts_alone(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                await pilot.press("g", "f2")
                await pilot.pause()
                return type(app.screen).__name__, app.modes.pending

        assert run(body()) == ("SettingsScreen", "")


class TestEscAwayFromTheQuery:
    """Esc on the list of the picker gives the focus back to the query."""

    @pytest.mark.parametrize(("settings", "normal"), [(Settings(), False), (VIM, True)])
    def test_esc_on_the_list_quits_nothing(self, settings, normal) -> None:
        app = IshApp(FakeSession(settings=settings), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(ResultList).focus()
                await pilot.press("escape")
                await pilot.pause()
                field = app.query_one(Input)
                return field.has_focus, app.modes.normal, app._exit

        assert run(body()) == (True, normal, False)

    def test_esc_on_the_filters_of_the_chat_gives_back_the_question(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(80, 30)) as pilot:
                await pilot.press("ctrl+f")
                assert not app.query_one("#question", QuestionField).has_focus
                await pilot.press("escape")
                await pilot.pause()
                return app.query_one("#question", QuestionField).has_focus, app._exit

        assert run(body()) == (True, False)


async def away(app: IshApp | ChatApp, pilot, how: str) -> None:
    """Give the focus to a widget other than the field, as a person does."""
    if how == "tab":
        await pilot.press("tab")
    elif how == "tab tab":
        await pilot.press("tab", "tab")
    else:
        await pilot.click(how)
    await pilot.pause()


class TestTheNormalModeActsAwayFromTheField:
    """The normal mode ignored j, k, J, K, and i once the field lost the focus.

    Only the field read the keys of the normal mode. Tab or a click gave
    the focus to the replies or a list, the normal mode stayed on, and
    each letter did nothing there. ``i`` turned the insert mode on and
    left the focus where it was, so the next letters typed nothing.
    """

    @pytest.mark.parametrize("width", [100, 140])
    @pytest.mark.parametrize(
        ("how", "focused"),
        [
            ("tab", "messages"),
            ("tab tab", "sources"),
            ("#messages", "messages"),
            ("#sources", "sources"),
        ],
    )
    def test_each_key_of_the_chat_acts(self, width: int, how: str, focused) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(width, 20)) as pilot:
                for n in range(4):
                    await ask(app, pilot, f"question {n}?", n + 1)
                await pilot.pause()
                messages = app.query_one("#messages", VerticalScroll)
                await chat_normal(app, pilot)
                await away(app, pilot, how)
                assert app.focused is not None
                assert (app.focused.id, app.modes.normal) == (focused, True)
                bottom = messages.scroll_y
                scrolled = []
                for key in ("k", "k", "j"):
                    await pilot.press(key)
                    await pilot.pause()
                    scrolled.append(bottom - messages.scroll_y)
                # A click on the list marks the source under it.
                first = sources_mark(app)
                marked = []
                for key in ("K", "K", "J"):
                    await pilot.press(key)
                    await pilot.pause()
                    marked.append(sources_mark(app))
                return scrolled, first, marked

        scrolled, first, marked = run(body())
        assert scrolled == [1, 2, 1]
        # The rows of the list: each question, then its one source.
        assert first in (5, 7)
        assert marked == [first - 2, first - 4, first - 2]

    @pytest.mark.parametrize("key", ["i", "a", "/"])
    @pytest.mark.parametrize("how", ["#messages", "#sources", "#types"])
    def test_a_key_of_the_chat_gives_back_the_question(self, key: str, how) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(100, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await chat_normal(app, pilot)
                if how == "#types":
                    await pilot.press("ctrl+f")
                    await pilot.pause()
                else:
                    await away(app, pilot, how)
                assert app.focused is not None
                assert app.focused.id == how[1:]
                await pilot.press(key, "w")
                await pilot.pause()
                field = app.query_one("#question", QuestionField)
                return field.has_focus, app.modes.normal, field.value

        assert run(body()) == (True, False, "w")

    def test_o_of_the_chat_opens_from_the_sources(self) -> None:
        editor = Editor()

        async def body():
            app = ChatApp(
                vim_session(), environ={"EDITOR": "vi"}, run=editor, leave=nullcontext
            )
            async with app.run_test(size=(100, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await chat_normal(app, pilot)
                await away(app, pilot, "#sources")
                await pilot.press("o")
                await pilot.pause()

        run(body())
        assert editor.calls == [["vi", "+1", "docs/boot.md"]]

    def test_a_key_that_is_no_command_goes_on_to_the_filters(self) -> None:
        """Space ticks a filter in the normal mode too."""

        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(100, 30)) as pilot:
                types = app.query_one("#types", SelectionList)
                await _until(lambda: types.option_count == 2)
                await chat_normal(app, pilot)
                await pilot.press("ctrl+f")
                await pilot.pause()
                assert types.has_focus
                await pilot.press("down", "space")
                await pilot.pause()
                return list(types.selected), app.modes.normal

        assert run(body()) == (["code"], True)

    @pytest.mark.parametrize("width", [100, 140])
    def test_each_key_of_the_picker_acts_on_the_list(self, width: int) -> None:
        flat = Settings(tui_keymap="vim", tui_group="flat")
        app = IshApp(FakeSession(numbered(6), settings=flat), Path("."))

        async def body():
            async with app.run_test(size=(width, 24)) as pilot:
                await normal(app, pilot)
                app.query_one(ResultList).focus()
                await pilot.pause()
                seen = []
                for keys in (("j", "j"), ("k",), ("G",), ("g", "g")):
                    await pilot.press(*keys)
                    await pilot.pause()
                    seen.append(highlighted(app))
                await pilot.press("i", "b")
                await pilot.pause()
                field = app.query_one(Input)
                return seen, field.has_focus, app.modes.normal, field.value

        assert run(body()) == ([2, 1, 5, 0], True, False, "b")

    def test_esc_on_a_list_cancels_a_chord(self) -> None:
        """g, then Esc on the sources, then g ran gg."""

        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(100, 20)) as pilot:
                for n in range(4):
                    await ask(app, pilot, f"question {n}?", n + 1)
                await pilot.pause()
                messages = app.query_one("#messages", VerticalScroll)
                await chat_normal(app, pilot)
                await away(app, pilot, "#sources")
                bottom = messages.scroll_y
                await pilot.press("g", "escape", "g")
                await pilot.pause()
                field = app.query_one("#question", QuestionField)
                return bottom - messages.scroll_y, app.modes.pending, field.has_focus

        assert run(body()) == (0, "g", True)


class TestTheFocusOutOfTheFieldStartsTheNormalMode:
    """Tab or a click out of the field left the window in the insert mode.

    The focus was on a list or the replies, where no key types, and the
    insert mode read no command, so each letter did nothing. Vim leaves
    the insert mode when the person leaves the text.
    """

    @pytest.mark.parametrize("how", ["tab", "tab tab", "#messages", "#sources"])
    def test_the_chat(self, how: str) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(100, 20)) as pilot:
                for n in range(4):
                    await ask(app, pilot, f"question {n}?", n + 1)
                await pilot.pause()
                messages = app.query_one("#messages", VerticalScroll)
                assert not app.modes.normal
                await away(app, pilot, how)
                seen = [app.modes.normal, prompt_of(app)]
                bottom = messages.scroll_y
                await pilot.press("k")
                await pilot.pause()
                seen.append(bottom - messages.scroll_y)
                await pilot.press("i", "x")
                await pilot.pause()
                field = app.query_one("#question", QuestionField)
                return [*seen, app.modes.normal, field.has_focus, field.value]

        assert run(body()) == [True, "❮", 1, False, True, "x"]

    def test_the_picker(self) -> None:
        app = vim_picker(numbered(6))

        async def body():
            async with app.run_test(size=(100, 24)) as pilot:
                await _ready(app, pilot)
                assert not app.modes.normal
                await pilot.click(ResultList)
                await pilot.pause()
                seen = [
                    app.modes.normal,
                    prompt_of(app),
                    "-- NORMAL --" in status_text(app),
                ]
                await pilot.press("a", "b")
                await pilot.pause()
                field = app.query_one(Input)
                return [*seen, app.modes.normal, field.value]

        assert run(body()) == [True, "❮", True, False, "b"]

    def test_the_standard_keymap_keeps_its_one_mode(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(100, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                await away(app, pilot, "#sources")
                return app.modes.normal

        assert run(body()) is False

    def test_a_focus_back_on_the_field_keeps_the_insert_mode(self) -> None:
        """The field can take the focus back before the window decides."""

        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.pause()
                app._left_the_field()
                return app.modes.normal

        assert run(body()) is False

    def test_a_screen_of_f1_keeps_the_insert_mode(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(100, 30)) as pilot:
                await pilot.press("f1")
                await pilot.pause()
                await pilot.press("escape")
                await pilot.pause()
                return app.modes.normal, app.query_one(
                    "#question", QuestionField
                ).has_focus

        assert run(body()) == (False, True)


class TestATerminalThatLosesTheFocusKeepsTheMode:
    """A look at another window of the desktop started the normal mode.

    The person came back to a field that took each letter as a command.
    """

    @staticmethod
    async def after(app: IshApp | ChatApp, *keys: str) -> list[tuple]:
        """Leave the terminal after *keys*, come back, and type an x."""
        seen = []
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await pilot.press(*keys)
            field = app.field
            for event in (events.AppBlur(), events.AppFocus()):
                app.post_message(event)
                await pilot.pause()
                seen.append((app.modes.normal, field.has_focus, prompt_of(app)))
            await pilot.press("x")
            await pilot.pause()
            seen.append(field.value)
        return seen

    def test_the_insert_mode_stays(self) -> None:
        for app in (vim_picker(), ChatApp(vim_session())):
            assert run(self.after(app, *"ab")) == [
                (False, False, "❯"),
                (False, True, "❯"),
                "abx",
            ]

    def test_the_normal_mode_stays(self) -> None:
        for app in (vim_picker(), ChatApp(vim_session())):
            assert run(self.after(app, *"ab", "escape")) == [
                (True, False, "❮"),
                (True, True, "❮"),
                "a",
            ]

    def test_tab_after_the_return_still_starts_the_normal_mode(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(100, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                app.post_message(events.AppBlur())
                await pilot.pause()
                app.post_message(events.AppFocus())
                await pilot.pause()
                kept = app.modes.normal
                await pilot.press("tab")
                await pilot.pause()
                return kept, app.modes.normal

        assert run(body()) == (False, True)


class TestTheViewOfThePreview:
    """alt+j and alt+k move the view of the preview in both windows."""

    def test_the_picker_moves_its_preview(self, tmp_path: Path) -> None:
        source = tmp_path / "long.py"
        source.write_text("".join(f"line_{n} = {n}\n" for n in range(1, 201)))
        long = replace(chunk("long"), path=source, text="", start_line=1, end_line=150)
        app = IshApp(FakeSession([long]), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                pane = app.query_one("#preview-pane", Static)
                await pilot.press("alt+j")
                await pilot.pause()
                down = pane.content
                await pilot.press("alt+k")
                await pilot.pause()
                assert isinstance(down, Source)
                assert isinstance(pane.content, Source)
                return down.top, pane.content.top, app.query_one(Input).value

        down, up, typed = run(body())
        assert down > 0
        assert (up, typed) == (0, "")

    def test_the_chat_moves_the_marked_source(self, tmp_path: Path) -> None:
        page = tmp_path / "boot.md"
        page.write_text("".join(f"line {n}\n" for n in range(1, 101)))
        session = Session(Chunk(page, "", "section", "markdown", "Boot", 1, 100))

        async def body():
            app = ChatApp(session)
            async with app.run_test(size=(120, 32)) as pilot:
                await ask(app, pilot, "why?", 1)
                await pilot.pause()
                preview = app.query_one("#preview", Static)
                await pilot.press("alt+j")
                await pilot.pause()
                shown = preview.content
                assert isinstance(shown, Source)
                return shown.top, shown.plain(30)[0]

        top, first = run(body())
        assert top > 0
        assert first.startswith(f"{1 + top:>3}  line {1 + top}")

    def test_a_preview_with_no_source_stays(self) -> None:
        app = IshApp(FakeSession([]), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("alt+j")
                await pilot.pause()
                await _until(lambda: empty_text(app))
                shown = str(app.query_one("#preview-pane", Static).content)
                return shown, empty_text(app)

        assert run(body()) == ("", "The index holds no chunk yet.")


class TestTheSecondKeyOfTheKeys:
    """GNOME Terminal and the terminal of VS Code keep F1, so ctrl+/ lists the keys."""

    @pytest.mark.parametrize("key", ["ctrl+underscore", "ctrl+slash"])
    def test_ctrl_slash_lists_the_keys(self, key: str) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press(key)
                await pilot.pause()
                return type(app.screen).__name__, app.query_one(Input).value

        assert run(body()) == ("KeysScreen", "")


class TestALongListOfKeysScrolls:
    """The keys of Vim did not show in a terminal of 80 by 24."""

    @staticmethod
    async def rows(app: IshApp | ChatApp, pilot) -> int:
        """Return how far the list of the keys is scrolled."""
        await pilot.pause()
        return round(app.screen.query_one(Vertical).scroll_y)

    def test_each_key_of_vim_shows_in_80_by_24(self) -> None:
        async def body(app: IshApp | ChatApp):
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.press("escape", "question_mark")
                await pilot.pause()
                box = app.screen.query_one(Vertical)
                assert str(box.border_subtitle) == "↑↓ more · any other key closes"
                seen = [await self.rows(app, pilot)]
                for key in ("down", "up", "j", "k", "ctrl+d", "ctrl+u"):
                    await pilot.press(key)
                    seen.append(await self.rows(app, pilot))
                await pilot.press("pagedown", "pagedown", "pagedown")
                end = await self.rows(app, pilot)
                assert end == box.max_scroll_y
                # No line of the keys of Vim is wider than the box.
                lines = str(app.screen.query_one("#key-list", Static).content)
                assert max(map(len, lines.splitlines())) <= box.content_size.width
                await pilot.press("x")
                await pilot.pause()
                return seen, type(app.screen).__name__

        for app in (vim_picker(), ChatApp(vim_session())):
            assert run(body(app)) == ([0, 2, 0, 2, 0, 11, 0], "Screen")

    def test_a_letter_closes_the_list_outside_the_normal_mode(self) -> None:
        async def body():
            app = ChatApp(vim_session())
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.press("f1")
                await pilot.pause()
                await pilot.press("j")
                await pilot.pause()
                return type(app.screen).__name__

        assert run(body()) == "Screen"

    def test_an_arrow_closes_a_list_that_shows_whole(self) -> None:
        async def body():
            app = IshApp(FakeSession(), Path("."))
            async with app.run_test(size=(100, 60)) as pilot:
                await _ready(app, pilot)
                await pilot.press("f1")
                await pilot.pause()
                subtitle = str(app.screen.query_one(Vertical).border_subtitle)
                await pilot.press("down")
                await pilot.pause()
                return subtitle, type(app.screen).__name__

        assert run(body()) == ("any key closes", "Screen")


class TestTheWindowWaitsUnderAScreen:
    """A key of the window waits while F1 or F2 is over it."""

    def test_ctrl_j_and_j_move_the_options_of_f2(self) -> None:
        app = IshApp(FakeSession(numbered(4)), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("f2")
                await pilot.pause()
                options = app.screen.query_one(OptionList)
                seen = []
                for key in ("ctrl+j", "ctrl+j", "j", "ctrl+k", "k", "k", "k"):
                    await pilot.press(key)
                    await pilot.pause()
                    seen.append(options.highlighted)
                return seen, highlighted(app)

        seen, behind = run(body())
        assert seen == [1, 2, 3, 2, 1, 0, 0]
        assert behind == 0

    @pytest.mark.parametrize("key", ["ctrl+k", "alt+j", "ctrl+t", "tab"])
    def test_a_key_of_the_window_closes_f1(self, key: str) -> None:
        app = IshApp(FakeSession(numbered(4)), Path("."), theme="ish-ink")

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("down", "f1")
                await pilot.pause()
                await pilot.press(key)
                await pilot.pause()
                return type(app.screen).__name__, highlighted(app), app.theme

        assert run(body()) == ("Screen", 1, "ish-ink")


class TestCtrlCAndCtrlQEndAWindowUnderAScreen:
    """ctrl+c and ctrl+q end the window while F1 or F2 is over it."""

    @pytest.mark.parametrize("screen", ["f1", "f2"])
    @pytest.mark.parametrize("key", ["ctrl+c", "ctrl+q"])
    def test_the_picker_ends(self, screen: str, key: str) -> None:
        app = IshApp(FakeSession(), Path("."))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press(screen)
                await pilot.pause()
                over = type(app.screen).__name__
                await pilot.press(key)
                await pilot.pause()
                return over

        over = run(body())
        assert over in ("KeysScreen", "SettingsScreen")
        assert app._exit
        assert app.return_value is None
        assert not app.return_code

    @pytest.mark.parametrize("screen", ["f1", "f2"])
    @pytest.mark.parametrize(("key", "code"), [("ctrl+c", 130), ("ctrl+q", 0)])
    def test_the_chat_ends_with_its_exit_code(
        self, screen: str, key: str, code: int
    ) -> None:
        app = ChatApp(Session())

        async def body():
            async with app.run_test(size=(80, 30)) as pilot:
                await pilot.press(screen)
                await pilot.pause()
                over = type(app.screen).__name__
                await pilot.press(key)
                await pilot.pause()
                return over

        over = run(body())
        assert over in ("KeysScreen", "SettingsScreen")
        assert app._exit
        assert (app.return_code or 0) == code


class TestTheSharedKeys:
    """The picker and the chat answer the shared keys in every keymap."""

    def test_ctrl_y_copies_the_place_in_the_picker_under_both_keymaps(self) -> None:
        async def body(app: IshApp, *, normal_mode: bool):
            copied: list[str] = []
            app.copy_to_clipboard = copied.append  # type: ignore[method-assign]
            # No result holds a "j". Let no search of it empty the list first.
            app.debounce = 60.0
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                if normal_mode:
                    await pilot.press("escape")
                await pilot.press("j", "ctrl+y")
                await pilot.pause()
            return copied

        standard = IshApp(FakeSession(numbered(3)), Path("."))
        # In the insert mode a letter types, so the first press moves nothing.
        assert run(body(standard, normal_mode=False)) == ["src/mod.py:1"]
        assert run(body(vim_picker(numbered(3)), normal_mode=True)) == ["src/mod.py:2"]

    def test_the_bar_of_the_picker_names_the_shared_keys_first(self) -> None:
        async def body(app: IshApp):
            async with app.run_test(size=(120, 24)) as pilot:
                await _ready(app, pilot)
                insert = keys_text(app)
                await pilot.press("escape")
                await pilot.pause()
                return insert, keys_text(app)

        standard, _ = run(body(IshApp(FakeSession(), Path("."))))
        assert standard.startswith(
            "↵ open  ^y copy  ^l ask  tab complete  f1 keys  ^g "
        )
        insert, normal = run(body(vim_picker()))
        assert insert.startswith("↵ open  ^y copy  ^l ask  tab complete  f1 keys")
        assert normal.startswith("o open  yy copy  ^l ask  ? keys  j/k move")

    def test_f1_of_the_picker_lists_the_shared_keys_first_in_each_group(self) -> None:
        async def body(app: IshApp):
            async with app.run_test(size=(100, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("f1")
                await pilot.pause()
                return key_groups(app)

        groups = run(body(IshApp(FakeSession(), Path("."))))
        assert list(groups) == ["Query", "Results", "Preview", "View"]
        assert groups["Query"] == ["ctrl+l, alt+enter", "tab"]
        assert groups["Results"][:2] == ["enter", "ctrl+y"]
        assert groups["View"][0] == "f1, ctrl+/"
        vim = run(body(vim_picker()))
        assert list(vim) == ["Query", "Results", "Preview", "View", "Normal mode"]
        assert vim["Query"] == ["ctrl+l, alt+enter", "tab"]
        assert vim["Results"][:2] == ["enter, o", "ctrl+y, yy"]
        assert vim["View"][0] == "f1, ctrl+/, ?"

    def test_ctrl_y_copies_the_place_of_the_marked_source_in_the_chat(self) -> None:
        async def body(app: ChatApp, *, normal_mode: bool):
            copied: list[str] = []
            app.copy_to_clipboard = copied.append  # type: ignore[method-assign]
            async with app.run_test(size=(80, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                if normal_mode:
                    await chat_normal(app, pilot)
                await pilot.press("ctrl+y")
                await pilot.pause()
                return copied, notices(app)

        for chat, normal_mode in (
            (ChatApp(Session()), False),
            (ChatApp(vim_session()), True),
        ):
            copied, said = run(body(chat, normal_mode=normal_mode))
            assert copied == ["docs/boot.md:1"]
            assert "Copied path:line" in said

    def test_ctrl_y_with_no_source_says_so(self) -> None:
        async def body():
            app = ChatApp(Session())
            copied: list[str] = []
            app.copy_to_clipboard = copied.append  # type: ignore[method-assign]
            async with app.run_test(size=(80, 30)) as pilot:
                await pilot.press("ctrl+y")
                await pilot.pause()
                return copied, notices(app)

        copied, said = run(body())
        assert copied == []
        assert "Mark a source in the list first." in said

    def test_the_bar_of_the_chat_names_the_shared_keys_first(self) -> None:
        async def body(app: ChatApp):
            async with app.run_test(size=(140, 30)) as pilot:
                await pilot.pause()
                insert = keys_text(app)
                await chat_normal(app, pilot)
                return insert, keys_text(app)

        insert, _ = run(body(ChatApp(Session())))
        assert insert == (
            "^o open  ^y copy  ↵ ask  f1 keys  / commands  ^l chats  ^n new"
            "  ^f filters  ^g large  ^s fewer sources  ^t theme  ^q quit"
        )
        _, normal = run(body(ChatApp(vim_session())))
        assert normal == (
            "o open  ^y copy  ↵ ask  ? keys  ^l chats  ^n new  ^f filters"
            "  yy copy answer  ^s fewer sources  j/k scroll  J/K sources"
            "  i insert  q quit"
        )


class TestAskFromTheSearch:
    """Ctrl+l and alt+enter end the picker with the query, for the chat to ask."""

    def picker(self, **given) -> tuple[IshApp, FakeSession]:
        settings = given.pop("settings", Settings())
        session = FakeSession(settings=settings)
        return IshApp(session, Path("."), asks=given.pop("asks", True)), session

    def test_alt_enter_ends_the_picker_with_the_query_and_its_filters(self) -> None:
        app, _session = self.picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "lang:python what resets?"
                await pilot.press("alt+enter")
                await pilot.pause()

        run(body())
        assert app.return_value == AskThis("lang:python what resets?")

    def test_a_picker_reads_the_bytes_of_alt_enter_as_one_key(
        self, monkeypatch
    ) -> None:
        monkeypatch.delitem(ANSI_SEQUENCES_KEYS, "\x1b\r", raising=False)
        self.picker()
        read = [e for e in XTermParser().feed("\x1b\r") if isinstance(e, events.Key)]
        assert [e.key for e in read] == ["alt+enter"]

    def test_alt_enter_asks_from_the_normal_mode_too(self) -> None:
        session = FakeSession(settings=VIM)
        app = IshApp(session, Path("."), asks=True)

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "what resets?"
                await pilot.press("escape")
                await pilot.press("alt+enter")
                await pilot.pause()

        run(body())
        assert app.return_value == AskThis("what resets?")

    def test_an_empty_query_asks_nothing(self) -> None:
        app, _session = self.picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                await pilot.press("alt+enter")
                await pilot.pause()
                return notices(app), app._exit

        said, ended = run(body())
        assert (
            "Add words to the query first. ctrl+l, alt+enter asks about them." in said
        )
        assert not ended

    def test_a_picker_with_no_terminal_output_says_it_cannot_ask(self) -> None:
        app, _session = self.picker(asks=False)

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "what resets?"
                await pilot.press("alt+enter")
                await pilot.pause()
                return notices(app), app._exit

        said, ended = run(body())
        assert "The chat needs a terminal. Run ish chat there." in said
        assert not ended

    def test_with_no_language_model_the_picker_says_what_to_set_and_stays(self) -> None:
        app, session = self.picker()
        session.no_model = True

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "what resets?"
                await pilot.press("alt+enter")
                await pilot.pause()
                return notices(app), app._exit

        said, ended = run(body())
        (text,) = said
        assert text.startswith("No language model is set.")
        assert "`language_model` and `allowed_language_models`" in text
        assert not ended

    def test_the_bars_and_the_lists_name_alt_enter_after_the_copy(self) -> None:
        async def body(app):
            async with app.run_test(size=(120, 24)) as pilot:
                await _ready(app, pilot)
                bar = keys_text(app)
                await pilot.press("f1")
                await pilot.pause()
                listed = str(app.screen.query_one("#key-list", Static).content)
                return bar, listed

        bar, listed = run(body(IshApp(FakeSession(), Path("."))))
        assert "^y copy  ^l ask  tab complete" in bar
        assert "ctrl+l, alt+enter" in listed

    def test_the_chat_asks_the_question_it_is_given_when_it_opens(self) -> None:
        session = Session()

        async def body():
            app = ChatApp(session, question="lang:python what resets?")
            async with app.run_test(size=(80, 30)) as pilot:
                await _until(lambda: bool(session.asked))
                await pilot.pause()
                return list(session.asked)

        assert [q for q, _brief in run(body())] == ["lang:python what resets?"]

    def test_ctrl_l_asks_in_the_insert_and_the_normal_mode(self) -> None:
        async def body(app: IshApp, *, normal_mode: bool):
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "what resets?"
                if normal_mode:
                    await pilot.press("escape")
                await pilot.press("ctrl+l")
                await pilot.pause()

        standard, _session = self.picker()
        run(body(standard, normal_mode=False))
        assert standard.return_value == AskThis("what resets?")
        vim = IshApp(FakeSession(settings=VIM), Path("."), asks=True)
        run(body(vim, normal_mode=True))
        assert vim.return_value == AskThis("what resets?")

    def test_a_query_of_filters_alone_asks_nothing_and_builds_no_model(self) -> None:
        for query in ("type:code", "lang:python  ", "type:"):
            app, session = self.picker()

            async def body(app=app, query=query):
                async with app.run_test(size=(80, 24)) as pilot:
                    await _ready(app, pilot)
                    app.query_one(Input).value = query
                    await pilot.press("ctrl+l")
                    await pilot.pause()
                    return notices(app), app._exit

            said, ended = run(body())
            assert said == [
                "Add words to the query first. ctrl+l, alt+enter asks about them."
            ]
            assert not ended
            assert session.prepared == 0

    def test_another_failure_of_the_model_shows_its_own_text(self) -> None:
        from ish.application.ports.language_model import LanguageModelError

        app, session = self.picker(settings=Settings(language_model="claude-cli"))
        session.broken = LanguageModelError("claude is not installed.")

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "what resets?"
                await pilot.press("ctrl+l")
                await pilot.pause()
                return notices(app), app._exit

        said, ended = run(body())
        assert said == ["claude is not installed."]
        assert not ended

    def test_an_error_that_is_no_model_error_shows_as_it_is(self) -> None:
        app, session = self.picker()
        session.broken = RuntimeError("disk full")

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "what resets?"
                await pilot.press("ctrl+l")
                await pilot.pause()
                return notices(app)

        assert run(body()) == ["disk full"]

    def test_the_chat_waits_for_the_refresh_before_it_asks(self) -> None:
        from tests.unit.interfaces.tui.test_chat import Refreshing

        session = Session()
        refresh = Refreshing()

        async def body():
            app = ChatApp(session, refresher=refresh, question="what resets?")  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.pause()
                before = list(session.asked)
                await refresh.call("on_ready", Reach())
                await _until(lambda: bool(session.asked))
                await pilot.pause()
                return before, [q for q, _brief in session.asked]

        before, after = run(body())
        assert before == []
        assert after == ["what resets?"]

    def test_the_chat_asks_after_a_refresh_that_failed_too(self) -> None:
        from tests.unit.interfaces.tui.test_chat import Refreshing

        session = Session()
        refresh = Refreshing()

        async def body():
            app = ChatApp(session, refresher=refresh, question="what resets?")  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await refresh.call("on_error", RuntimeError("disk full"))
                await _until(lambda: bool(session.asked))
                await pilot.pause()
                return [q for q, _brief in session.asked]

        assert run(body()) == ["what resets?"]

    def test_the_chat_asks_when_another_program_holds_the_index(self) -> None:
        """The refresh of that program can take hours."""
        from tests.unit.interfaces.tui.test_chat import Refreshing

        session = Session()
        refresh = Refreshing()

        async def body():
            app = ChatApp(session, refresher=refresh, question="what resets?")  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.pause()
                for _ in range(2):
                    await refresh.call("on_step", Progress(WAIT))
                await _until(lambda: bool(session.asked))
                await pilot.pause()
                return [q for q, _brief in session.asked]

        assert run(body()) == ["what resets?"]

    def test_a_waiting_question_shows_from_the_first_frame_with_a_note(self) -> None:
        from tests.unit.interfaces.tui.test_chat import Refreshing

        session = Session()
        refresh = Refreshing()

        async def body():
            app = ChatApp(session, refresher=refresh, question="what resets?")  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.pause()
                first = (
                    [str(w.content) for w in app.query(".question")],
                    [str(w.content) for w in app.query(".aside")],
                    app.query_one("#question", QuestionField).value,
                )
                await refresh.call("on_step", Progress(EMBED, done=0, total=40))
                await pilot.pause()
                step = [str(w.content) for w in app.query(".aside")]
                return first, step, list(session.asked)

        (said, notes, field), step, asked = run(body())
        assert said == ["what resets?"]
        assert notes == ["Waits for the index."]
        assert field == ""
        assert step == ["Waits for the index. Embedding 40 chunks (0 reused)…"]
        assert asked == []

    def test_text_typed_while_the_question_waits_stays_in_the_field(self) -> None:
        from tests.unit.interfaces.tui.test_chat import Refreshing

        session = Session()
        refresh = Refreshing()

        async def body():
            app = ChatApp(session, refresher=refresh, question="what resets?")  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.pause()
                await pilot.press(*"my own")
                await refresh.call("on_ready", Reach())
                await _until(lambda: bool(session.asked))
                await pilot.pause()
                return (
                    app.query_one("#question", QuestionField).value,
                    [q for q, _brief in session.asked],
                    [str(w.content) for w in app.query(".question")],
                )

        field, asked, said = run(body())
        assert field == "my own"
        assert asked == ["what resets?"]
        assert said == ["what resets?"]

    def test_a_question_the_person_sends_first_comes_after_the_waiting_one(
        self,
    ) -> None:
        from tests.unit.interfaces.tui.test_chat import Refreshing

        session = Session()
        refresh = Refreshing()

        async def body():
            app = ChatApp(session, refresher=refresh, question="what resets?")  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.pause()
                await ask(app, pilot, "and then?", 1)
                await _until(lambda: not app.answering)
                await ask(app, pilot, "and then?", 2)
                return (
                    [q for q, _brief in session.asked],
                    [str(w.content) for w in app.query(".question")],
                )

        asked, said = run(body())
        assert asked[0] == "what resets?"
        # The second question carries the history, so the first is its past.
        assert asked[1].startswith("This is a chat.")
        assert asked[1].endswith("Question: and then?")
        assert said[0] == "what resets?"
        assert said.index("and then?") > 0

    def test_a_waiting_question_is_a_question_and_never_a_command(self) -> None:
        for text in ("/etc/config parse", ":q", "/more"):
            session = Session()

            async def body(text=text, session=session):
                app = ChatApp(session, question=text)
                async with app.run_test(size=(120, 30)) as pilot:
                    await _until(lambda: bool(session.asked))
                    await pilot.pause()
                    return app.is_running, [q for q, _brief in session.asked]

            running, asked = run(body())
            assert running
            assert asked == [text]

    def test_a_refresh_with_no_index_asks_at_once(self) -> None:
        from tests.unit.interfaces.tui.test_chat import Refreshing

        session = Session()
        refresh = Refreshing()

        async def body():
            app = ChatApp(session, refresher=refresh, question="what resets?")  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.pause()
                await refresh.call("on_ready", Reach(missing="No index here."))
                await _until(lambda: bool(session.asked))
                return [q for q, _brief in session.asked]

        assert run(body()) == ["what resets?"]

    def test_ctrl_n_drops_the_waiting_question(self) -> None:
        from tests.unit.interfaces.tui.test_chat import Refreshing

        session = Session()
        refresh = Refreshing()

        async def body():
            app = ChatApp(session, refresher=refresh, question="what resets?")  # type: ignore[arg-type]
            async with app.run_test(size=(120, 30)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+n")
                await pilot.pause()
                await refresh.call("on_ready", Reach())
                await pilot.pause()
                return list(session.asked), len(app.query(".question"))

        assert run(body()) == ([], 0)

    def test_a_tree_with_no_index_stays_in_the_picker_with_the_notice(self) -> None:
        app, session = self.picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                session.missing = "src has no index yet. Run ish index src to make one."
                app.query_one(Input).value = "what resets?"
                await pilot.press("ctrl+l")
                await pilot.pause()
                return notices(app), app._exit

        said, ended = run(body())
        assert said == ["src has no index yet. Run ish index src to make one."]
        assert not ended
        assert session.prepared == 0

    def test_a_tree_read_through_the_sources_beside_it_still_asks(self) -> None:
        app, session = self.picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                session.missing = "src has no index yet."
                session.beside = True
                app.query_one(Input).value = "what resets?"
                await pilot.press("ctrl+l")
                await pilot.pause()

        run(body())
        assert app.return_value == AskThis("what resets?")


class TestTheMarkOfAResult:
    """A bold number marks a line of the result, and the accent color a hit."""

    @staticmethod
    def hit(tmp_path: Path) -> Chunk:
        source = tmp_path / "mod.py"
        source.write_text(
            "".join(f"line_{n} = {n}\n" for n in (1, 2, 3)) + "needle = 4\nz = 5\n"
        )
        return replace(chunk("needle"), path=source, text="", start_line=2, end_line=5)

    def test_the_picker_tints_the_lines_that_hold_a_word_of_the_query(
        self, tmp_path: Path
    ) -> None:
        app = IshApp(FakeSession([self.hit(tmp_path)]), Path("."))

        async def body():
            async with app.run_test(size=(100, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "needle"
                box = app.query_one("#search-box")
                await _until(lambda: "ms" in str(box.border_subtitle))
                await _idle(app)
                shown = app.query_one("#preview-pane", Static).content
                assert isinstance(shown, Source)
                return shown.marked, shown.lit_lines()

        marked, lit = run(body())
        assert marked == range(2, 6)
        assert lit == [4]

    def test_the_numbers_have_the_colors_that_read_in_the_theme(
        self, tmp_path: Path
    ) -> None:
        """The number of a hit was 1.5:1 on the ground of textual-light."""
        app = IshApp(FakeSession([self.hit(tmp_path)]), Path("."))
        app.theme = "textual-light"

        async def body():
            async with app.run_test(size=(100, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "needle"
                box = app.query_one("#search-box")
                await _until(lambda: "ms" in str(box.border_subtitle))
                await _idle(app)
                pane = app.query_one("#preview-pane", Static)
                drawn = {}
                for row in range(pane.size.height):
                    for part in pane.render_line(row):
                        if part.text.strip().isdigit() and part.style is not None:
                            drawn.setdefault(int(part.text), part.style)
                return drawn

        drawn = run(body())
        colors = number_colors(app.theme_variables)
        for number, name in ((1, "line-number"), (4, "line-number-hit")):
            assert drawn[number].color.get_truecolor().hex == colors[name]

    def test_a_picker_with_no_query_marks_the_result_with_no_hit(
        self, tmp_path: Path
    ) -> None:
        app = IshApp(FakeSession([self.hit(tmp_path)]), Path("."))

        async def body():
            async with app.run_test(size=(100, 24)) as pilot:
                await _ready(app, pilot)
                await _idle(app)
                shown = app.query_one("#preview-pane", Static).content
                assert isinstance(shown, Source)
                return shown.marked, shown.lit_lines()

        assert run(body()) == (range(2, 6), [])

    def test_the_chat_marks_each_line_of_a_source_with_no_hit(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(140, 30)) as pilot:
                await ask(app, pilot, "why?", 1)
                shown = app.query_one("#preview", Static).content
                assert isinstance(shown, Source)
                return shown.marked, shown.lit_lines(), len(shown.plain(40))

        marked, lit, height = run(body())
        assert len(marked) == height
        assert lit == []


class TestTheKeyBarFitsItsWidth:
    """A bar drops the keys of its screen, last first, and keeps the way out."""

    WIDTHS = (80, 100, 140)

    @staticmethod
    async def bars(app, width: int, *, normal: bool, picker: bool) -> str:
        async with app.run_test(size=(width, 30)) as pilot:
            if picker:
                await _ready(app, pilot)
            else:
                await pilot.pause()
            if normal:
                await pilot.press("escape")
                await pilot.pause()
            return keys_text(app)

    def test_the_picker_keeps_its_shared_keys_and_the_way_out(self) -> None:
        for width in self.WIDTHS:
            standard = run(
                self.bars(
                    IshApp(FakeSession(), Path(".")), width, normal=False, picker=True
                )
            )
            vim = run(self.bars(vim_picker(), width, normal=False, picker=True))
            normal = run(self.bars(vim_picker(), width, normal=True, picker=True))
            for bar in (standard, vim, normal):
                assert len(bar) <= width - 2
                assert "…" not in bar
                assert "^l ask" in bar
            assert standard.startswith("↵ open  ^y copy  ^l ask")
            assert standard.endswith("esc quit")
            assert vim.endswith("esc normal")
            assert normal.endswith("i insert  q quit")

    def test_the_picker_drops_its_own_keys_from_the_last_one_up(self) -> None:
        wide = run(
            self.bars(IshApp(FakeSession(), Path(".")), 140, normal=False, picker=True)
        )
        narrow = run(
            self.bars(IshApp(FakeSession(), Path(".")), 80, normal=False, picker=True)
        )
        assert "^t theme" in wide
        assert "^t theme" not in narrow
        assert "^g " in narrow

    def test_the_chat_keeps_its_shared_keys_and_the_way_out(self) -> None:
        for width in self.WIDTHS:
            insert = run(
                self.bars(ChatApp(Session()), width, normal=False, picker=False)
            )
            normal = run(
                self.bars(ChatApp(vim_session()), width, normal=True, picker=False)
            )
            for bar in (insert, normal):
                assert len(bar) <= width - 2
                assert "…" not in bar
            assert insert.startswith("^o open  ^y copy  ↵ ask  f1 keys")
            assert insert.endswith("^q quit")
            assert normal.startswith("o open  ^y copy  ↵ ask  ? keys")
            assert normal.endswith("i insert  q quit")

    def test_a_resize_cuts_the_bar_again(self) -> None:
        async def body():
            app = ChatApp(Session())
            async with app.run_test(size=(140, 30)) as pilot:
                await pilot.pause()
                wide = keys_text(app)
                await pilot.resize_terminal(80, 30)
                await pilot.pause()
                return wide, keys_text(app)

        wide, narrow = run(body())
        assert "^t theme" in wide
        assert len(narrow) <= 78


class TestTheMarkOfAPage:
    """The text of a page or a slide is the whole result, so each line is marked."""

    def test_the_picker_marks_each_line_and_the_query_picks_the_hits(
        self, tmp_path: Path
    ) -> None:
        from ish.domain.location import PageRange

        page = replace(chunk("needle"), path=tmp_path / "f.pdf", place=PageRange(4, 4))
        session = FakeSession([page])
        session.parsed["needle"] = "one\ntwo\nneedle three\nfour\n"
        app = IshApp(session, Path("."))

        async def body():
            async with app.run_test(size=(100, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "needle"
                box = app.query_one("#search-box")
                await _until(lambda: "ms" in str(box.border_subtitle))
                await _idle(app)
                shown = app.query_one("#preview-pane", Static).content
                assert isinstance(shown, Source)
                return shown.marked, shown.lit_lines()

        marked, lit = run(body())
        assert list(marked) == [1, 2, 3, 4]
        assert lit == [3]

    def test_an_ansi_theme_marks_the_result_and_its_hit(self, tmp_path: Path) -> None:
        source = tmp_path / "mod.py"
        source.write_text("a = 1\nneedle = 2\nb = 3\n")
        hit = replace(chunk("needle"), path=source, text="", start_line=1, end_line=3)
        app = IshApp(FakeSession([hit]), Path("."), theme="ansi-dark")

        async def body():
            async with app.run_test(size=(100, 24)) as pilot:
                await _ready(app, pilot)
                app.query_one(Input).value = "needle"
                box = app.query_one("#search-box")
                await _until(lambda: "ms" in str(box.border_subtitle))
                await _idle(app)
                shown = app.query_one("#preview-pane", Static).content
                assert isinstance(shown, Source)
                return shown.marked, shown.lit_lines()

        assert run(body()) == (range(1, 4), [2])


class TestTheKeyBarOfANarrowTerminal:
    """The bar names the way out and cuts no key inside a word."""

    @pytest.mark.parametrize("width", [40, 60, 80])
    def test_the_picker_bar_holds_no_cut_key(self, width: int) -> None:
        async def body(app: IshApp, *, normal_mode: bool):
            async with app.run_test(size=(width, 24)) as pilot:
                await _ready(app, pilot)
                if normal_mode:
                    await pilot.press("escape")
                    await pilot.pause()
                return keys_text(app)

        standard = run(body(IshApp(FakeSession(), Path(".")), normal_mode=False))
        vim = run(body(vim_picker(), normal_mode=False))
        normal = run(body(vim_picker(), normal_mode=True))
        for bar in (standard, vim, normal):
            assert "…" not in bar
            assert len(bar) <= width - 2
        assert standard.endswith("esc quit")
        assert vim.endswith("esc normal")
        assert normal.endswith("q quit")

    def test_the_cut_drops_the_shared_keys_from_the_last_one_then_the_way_out(
        self,
    ) -> None:
        from ish.interfaces.tui.frame import fitting

        keys = [("a", "one"), ("b", "two"), ("c", "three"), ("x", "out"), ("y", "end")]
        assert fitting(keys, 27, front=3, back=2) == [*keys[:2], *keys[3:]]
        assert fitting(keys, 19, front=3, back=2) == [keys[0], *keys[3:]]
        assert fitting(keys, 12, front=3, back=2) == keys[3:]
        assert fitting(keys, 5, front=3, back=2) == keys[4:]


class TestAGoneDocumentInThePicker:
    def test_a_slide_whose_file_is_gone_shows_a_message_with_no_mark(
        self, tmp_path: Path
    ) -> None:
        from ish.domain.location import PageRange

        page = replace(
            chunk("needle"), path=tmp_path / "gone.pdf", place=PageRange(4, 4)
        )
        page = replace(page, text="")
        app = IshApp(FakeSession([page]), Path("."))

        async def body():
            async with app.run_test(size=(100, 24)) as pilot:
                await _ready(app, pilot)
                shown = app.query_one("#preview-pane", Static).content
                assert isinstance(shown, Source)
                return shown.marked, shown.lit_lines()

        assert run(body()) == (range(0), [])


class TestTheNormalModeEditsTheText:
    """``editing`` edits the query and the question in the normal mode."""

    def test_the_keys_of_vim_edit_the_query_of_the_picker(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                field = app.query_one(Input)
                seen = []

                async def after(*keys: str) -> None:
                    await pilot.press(*keys)
                    await pilot.pause()
                    seen.append((field.value, field.cursor_position, app.modes.normal))

                await after("a", "b", "space", "c", "d", "escape")
                await after("h", "h")
                await after("x")
                await after("u")
                await after("0", "c", "w")
                await after("z", "escape")
                await after("u")
                await after("d", "d")
                return seen

        assert run(body()) == [
            ("ab cd", 4, True),
            ("ab cd", 2, True),
            ("abcd", 2, True),
            ("ab cd", 2, True),
            (" cd", 0, False),
            ("z cd", 0, True),
            ("ab cd", 0, True),
            ("", 0, True),
        ]

    def test_objects_counts_finds_the_dot_and_the_register(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                field = app.query_one(Input)
                seen = []

                async def after(*keys: str) -> None:
                    await pilot.press(*keys)
                    await pilot.pause()
                    seen.append((field.value, field.cursor_position, app.modes.normal))

                await after(*"one", "space", *"two", "space", *"six", "escape")
                await after("0", *"ciw", "x", "escape")
                await after("w", "full_stop")
                await after("f", "s")
                await after("d", "2", "b")
                await after("p")
                # A field of the terminal holds one line, and p keeps it so.
                await after("d", "d", "p")
                await after("2", "i", "y", "escape")
                return seen

        assert run(body()) == [
            ("one two six", 10, True),
            ("x two six", 0, True),
            ("x x six", 2, True),
            ("x x six", 4, True),
            ("six", 0, True),
            ("sx x ix", 4, True),
            ("sx x ix", 0, True),
            ("yysx x ix", 1, True),
        ]

    def test_a_count_moves_the_list_from_the_query_and_from_the_list(self) -> None:
        app = vim_picker(numbered(20))

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await normal(app, pilot)
                seen = []
                for keys in ("12j", "5k", "99j"):
                    await pilot.press(*keys)
                    await pilot.pause()
                    seen.append(highlighted(app))
                app.query_one(ResultList).focus()
                await pilot.press(*"4k")
                await pilot.pause()
                return [*seen, highlighted(app)]

        assert run(body()) == [12, 7, 19, 15]

    def test_a_letter_on_the_list_edits_nothing_and_i_goes_back(self) -> None:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                field = app.query_one(Input)
                await pilot.press("a", "b", "tab")
                app.query_one(ResultList).focus()
                await pilot.pause()
                await pilot.press("x", "d", "d", "u")
                await pilot.pause()
                kept = field.value, app.modes.pending
                await pilot.press("I")
                await pilot.pause()
                return kept, field.has_focus, field.cursor_position, app.modes.normal

        assert run(body()) == (("ab", ""), True, 0, False)

    def test_a_sent_question_leaves_nothing_to_take_back(self) -> None:
        app = ChatApp(Session(), environ={})
        app.modes.use("vim")

        async def body():
            async with app.run_test() as pilot:
                await pilot.press("w", "h", "y", "enter")
                await pilot.pause()
                await pilot.press("escape", "u")
                await pilot.pause()
                return app.query_one("#question", QuestionField).value

        assert run(body()) == ""


async def answered(app: ChatApp, pilot) -> None:
    """Wait until the chat has no reply that runs."""
    for _ in range(200):
        await pilot.pause(0.01)
        if not app.answering:
            return
    raise AssertionError("No reply ended.")


class TestTheUndoFitsTheText:
    """``u`` never brings back a text from before the program wrote the field."""

    def test_u_after_an_edit_command_does_not_bring_back_a_draft(self) -> None:
        app = ChatApp(vim_session(), environ={})
        app.modes.use("vim")

        async def body():
            async with app.run_test() as pilot:
                field = app.query_one("#question", QuestionField)
                await pilot.press(*"first", "enter")
                await answered(app, pilot)
                await pilot.press(*"old", "escape", "x", "A")
                await pilot.pause()
                field.value = "/edit"
                await pilot.press("enter")
                await pilot.pause()
                taken = field.value
                # Esc cancels the edit, which empties the field.
                await pilot.press("escape", "u")
                await pilot.pause()
                return taken, field.value

        assert run(body()) == ("first", "")

    def test_u_after_a_cancelled_edit_leaves_the_field_empty(self) -> None:
        app = ChatApp(vim_session(), environ={})
        app.modes.use("vim")

        async def body():
            async with app.run_test() as pilot:
                await pilot.press("a", "b", "enter")
                await pilot.pause()
                await answered(app, pilot)
                app.begin_edit()
                await pilot.press("x", "escape", "x")
                app.action_cancel_edit()
                await pilot.press("u")
                await pilot.pause()
                return app.query_one("#question", QuestionField).value

        assert run(body()) == ""

    def test_u_after_a_taken_command_keeps_the_command(self) -> None:
        app = ChatApp(vim_session(), environ={})
        app.modes.use("vim")

        async def body():
            async with app.run_test() as pilot:
                field = app.query_one("#question", QuestionField)
                await pilot.press("slash", "r", "e", "t", "tab")
                await pilot.pause()
                taken = field.value
                # The first Esc may only close the list.
                await pilot.press("escape", "escape", "u")
                await pilot.pause()
                return taken, field.value

        taken, after = run(body())
        assert taken.startswith("/retry")
        assert after == taken

    def test_u_after_a_new_chat_keeps_the_draft(self) -> None:
        app = ChatApp(vim_session(), environ={})
        app.modes.use("vim")

        async def body():
            async with app.run_test() as pilot:
                await pilot.press("a", "b", "escape", "x")
                await pilot.pause()
                app.action_new_chat()
                await pilot.press("u")
                await pilot.pause()
                return app.query_one("#question", QuestionField).value

        assert run(body()) == "a"


class TestAChordEndsWhenTheCursorMoves:
    """A click, a lost focus, and a moved cursor drop the first key."""

    @staticmethod
    def _after(between) -> tuple[str, str]:
        app = vim_picker()

        async def body():
            async with app.run_test(size=(80, 24)) as pilot:
                await _ready(app, pilot)
                field = app.query_one(Input)
                await pilot.press(*"ab", "space", *"cd", "escape", "0", "d")
                await between(app, pilot)
                await pilot.pause()
                pending = app.modes.pending
                field.focus()
                await pilot.press("w")
                await pilot.pause()
                return pending, field.value

        return run(body())

    def test_a_click_on_the_field(self) -> None:
        async def click(app, pilot) -> None:
            await pilot.click(Input, offset=(9, 0))

        assert self._after(click) == ("", "ab cd")

    def test_a_click_on_the_list(self) -> None:
        async def click(app, pilot) -> None:
            app.query_one(ResultList).focus()

        assert self._after(click) == ("", "ab cd")

    def test_a_terminal_that_loses_the_focus(self) -> None:
        async def blur(app, pilot) -> None:
            app.post_message(events.AppBlur())

        assert self._after(blur) == ("", "ab cd")

    def test_a_cursor_that_something_else_moved(self) -> None:
        async def move(app, pilot) -> None:
            app.query_one(Input).cursor_position = 3

        pending, value = self._after(move)
        assert (pending, value) == ("d", "ab cd")

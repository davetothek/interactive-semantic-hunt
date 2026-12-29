"""Test the stop of an answer in the chat of the terminal, and where a reply shows."""

import asyncio
import threading
from collections.abc import Callable
from typing import Any

import pytest
from textual._callback import invoke
from textual.containers import VerticalScroll
from textual.widgets import Markdown

from ish.application.answer import (
    SEARCHING,
    Answer,
    AnswerBlock,
    AnswerPart,
    AnswerStep,
)
from ish.interfaces.conversation import STOPPED, STOPPED_STAYS, WAIT
from ish.interfaces.tui.chat import ChatApp
from ish.interfaces.tui.question import QuestionField
from ish.interfaces.tui.replies import Replies
from ish.settings import Settings
from tests.unit.interfaces.tui.fakes import WATCHDOG, Session, ask, lines, replies

PATIENCE = 60.0
VIM = Settings(tui_keymap="vim")
LONG = "\n\n".join(f"Line {n} of a long answer." for n in range(60))


def _block(text: str) -> AnswerBlock:
    return AnswerBlock("prose", parts=(AnswerPart(text, (WATCHDOG,)),))


class Slow(Session):
    """A session whose first answers work until a stop ends them.

    An answer gives each of *blocks* first, and *then* after ``more``. With
    *lingers*, its thread ends only after ``release``, as a call that no stop
    can end does.
    """

    def __init__(
        self, *blocks: str, slow: int = 1, lingers: bool = False, then: str = ""
    ) -> None:
        super().__init__()
        self.blocks = blocks
        self.then = then
        self.more = threading.Event()
        self.slow = slow
        self.lingers = lingers
        self.works = threading.Event()
        self.release = threading.Event()
        # What the answer tries to show after the stop.
        self.late: list[BaseException] = []
        # The text of each answer that no one stops.
        self.text = "The watchdog resets the board."

    def ask(self, question: str, *, brief: bool = False, reading=None, **kw) -> Answer:
        self.asked.append((question, brief))
        if self.slow == 0:
            part = AnswerPart(self.text, (WATCHDOG,))
            blocks = (AnswerBlock("prose", parts=(part,)),)
            return Answer(
                parts=(part,), covered=True, sources=(WATCHDOG,), blocks=blocks
            )
        self.slow -= 1
        kw["on_step"](AnswerStep(SEARCHING))
        for text in self.blocks:
            kw["on_block"](_block(text))
        ended = threading.Event()
        with reading.stop.ends(ended.set):
            self.works.set()
            if self.then:
                assert self.more.wait(PATIENCE)
                kw["on_block"](_block(self.then))
            assert ended.wait(PATIENCE)
            try:
                kw["on_block"](_block("It is late."))
            except BaseException as exc:
                self.late.append(exc)
            if self.lingers:
                assert self.release.wait(PATIENCE)
        raise AssertionError("the answer went on")


async def until(pilot, true: Callable[[], bool]) -> None:
    """Wait until *true* holds, and let the window run."""
    for _ in range(3000):
        if true():
            await pilot.pause()
            return
        await asyncio.sleep(0.02)
    raise AssertionError("it never came")


async def working(pilot, session: Slow, line: str = "why?") -> None:
    """Send *line*, and wait until the model works on it."""
    session.works.clear()
    pilot.app.query_one("#question", QuestionField).value = line
    await pilot.press("enter")
    await until(pilot, session.works.is_set)


def run(app: ChatApp, body, size: tuple[int, int] = (100, 30)) -> None:
    async def whole() -> None:
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            await body(pilot)

    asyncio.run(whole())


def border(app: ChatApp) -> str:
    return str(app.query_one("#ask-box").border_subtitle)


def with_keymap(session: Slow, settings: Settings) -> Slow:
    session.settings = settings
    return session


class TestStop:
    """No key ended an answer, and the model worked on for up to a minute."""

    @pytest.mark.parametrize("key", ["escape", "ctrl+c"])
    def test_a_key_stops_the_answer_and_keeps_what_it_showed(self, key: str) -> None:
        session = Slow("The first block.")
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session)
            await pilot.press(key)
            assert not app.answering
            await until(pilot, lambda: STOPPED in replies(app)[-1])
            shown = replies(app)[-1]
            assert shown.index("The first block.") < shown.index(STOPPED)
            assert app.conversation.chat.turns == ()
            await until(pilot, lambda: bool(session.late))
            assert "late" not in replies(app)[-1]
            # The field takes the next question at once.
            await ask(app, pilot, "and then?", 2)
            assert "resets the board" in replies(app)[-1]
            assert STOPPED in replies(app)[0]

        run(app, body)
        assert app.return_code is None

    def test_a_block_that_waits_on_the_loop_stays_off_the_screen(self) -> None:
        """The thread wrote it before the stop, and the loop runs it after."""
        session = Slow("The first block.", then="The block that waits.")
        app = ChatApp(session)
        queued = threading.Event()

        async def body(pilot) -> None:
            await working(pilot, session)
            loop = asyncio.get_running_loop()

            def hand_over(call: Callable[..., Any], *args: Any) -> None:
                # As Textual does, and say when the loop has it.
                waits = asyncio.run_coroutine_threadsafe(invoke(call, *args), loop)
                queued.set()
                waits.result(PATIENCE)

            app.call_from_thread = hand_over  # type: ignore[method-assign]
            # Hold the loop, so the block waits on it until after the stop.
            session.more.set()
            assert queued.wait(PATIENCE)
            app.stop_answer()
            await until(pilot, lambda: STOPPED in replies(app)[-1])
            await until(pilot, lambda: bool(session.late))
            assert "The first block." in replies(app)[-1]
            assert "The block that waits." not in replies(app)[-1]

        run(app, body)

    def test_a_stop_before_the_first_block_shows_the_text_alone(self) -> None:
        session = Slow()
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session)
            await pilot.press("escape")
            await until(pilot, lambda: replies(app) == [STOPPED])

        run(app, body)

    def test_a_second_ctrl_c_ends_the_chat(self) -> None:
        session = Slow()
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session)
            await pilot.press("ctrl+c")
            assert app.return_code is None
            await pilot.press("ctrl+c")

        run(app, body)
        assert app.return_code == 130

    def test_ctrl_c_with_selected_text_copies_and_stops_nothing(self) -> None:
        session = Slow()
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session)
            field = app.query_one("#question", QuestionField)
            field.value = "copy me"
            field.select_all()
            await pilot.press("ctrl+c")
            assert app.clipboard == "copy me"
            assert app.answering
            await pilot.press("escape")

        run(app, body)

    def test_a_second_esc_after_the_stop_does_no_harm(self) -> None:
        session = Slow()
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session)
            app.query_one("#question", QuestionField).value = "a draft"
            await pilot.press("escape", "escape")
            await until(pilot, lambda: replies(app) == [STOPPED])
            assert app.query_one("#question", QuestionField).value == "a draft"
            assert app.is_running
            assert app.focused is app.query_one("#question")

        run(app, body)

    def test_a_key_that_comes_as_the_answer_is_kept_ends_no_chat(self) -> None:
        """The answer won, and the window still draws it."""
        session = Slow(slow=0)
        app = ChatApp(session)

        async def body(pilot) -> None:
            app.answering = True
            await pilot.press("ctrl+c")
            assert app.return_code is None
            assert app.answering
            app.answering = False

        run(app, body)

    def test_esc_from_the_sources_stops_too(self) -> None:
        session = Slow(slow=0)
        app = ChatApp(session)

        async def body(pilot) -> None:
            await ask(app, pilot, "first?", 1)
            session.slow = 1
            await working(pilot, session)
            app.query_one("#sources").focus()
            await pilot.pause()
            await pilot.press("escape")
            assert not app.answering

        run(app, body)

    def test_a_chat_that_ends_stops_its_answer(self) -> None:
        """The thread of the window goes with it, and its model does not."""
        session = Slow()
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session)
            await pilot.press("ctrl+q")

        run(app, body)
        app.readers()[0].join()
        assert len(session.late) == 1


class TestTheNextQuestion:
    def test_it_waits_for_the_thread_and_gets_its_own_answer(self) -> None:
        session = Slow("The first block.", lingers=True)
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session, "first?")
            await pilot.press("escape")
            app.query_one("#question", QuestionField).value = "second?"
            await pilot.press("enter")
            assert app.answering
            await until(pilot, lambda: STOPPED in replies(app)[0])
            assert app.answering
            session.release.set()
            await until(pilot, lambda: not app.answering)
            assert "resets the board" in replies(app)[-1]
            assert "resets" not in replies(app)[0]
            assert [t.question for t in app.conversation.chat.turns] == ["second?"]

        run(app, body)

    def test_a_question_that_waits_for_the_thread_stops_too(self) -> None:
        session = Slow(lingers=True)
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session, "first?")
            await pilot.press("escape")
            app.query_one("#question", QuestionField).value = "second?"
            await pilot.press("enter")
            await pilot.press("escape")
            await until(pilot, lambda: replies(app) == [STOPPED, STOPPED])
            session.release.set()
            app.query_one("#question", QuestionField).value = "/retry"
            await pilot.press("enter")
            await until(pilot, lambda: not app.answering)
            assert len(session.asked) == 2
            assert [t.question for t in app.conversation.chat.turns] == ["second?"]

        run(app, body)

    def test_retry_takes_the_place_of_the_stopped_reply(self) -> None:
        session = Slow("The first block.")
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session)
            await pilot.press("escape")
            await until(pilot, lambda: STOPPED in replies(app)[-1])
            app.query_one("#question", QuestionField).value = "/retry"
            await pilot.press("enter")
            await until(pilot, lambda: not app.answering)
            assert len(replies(app)) == 1
            assert "resets the board" in replies(app)[0]
            assert lines(app, ".question")[0] == "why?"

        run(app, body)

    def test_a_retry_that_is_stopped_too_leaves_one_reply_to_replace(self) -> None:
        session = Slow("The first block.", slow=2)
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session)
            await pilot.press("escape")
            await until(pilot, lambda: STOPPED in replies(app)[-1])
            await working(pilot, session, "/retry")
            await pilot.press("escape")
            await until(pilot, lambda: STOPPED in replies(app)[-1])
            assert len(replies(app)) == 2
            app.query_one("#question", QuestionField).value = "/retry"
            await pilot.press("enter")
            await until(pilot, lambda: not app.answering)
            assert len(replies(app)) == 1
            assert "resets the board" in replies(app)[0]

        run(app, body)

    def test_a_stopped_more_keeps_the_last_answer(self) -> None:
        session = Slow(slow=0)
        app = ChatApp(session)

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            session.slow = 1
            await working(pilot, session, "/more")
            await pilot.press("escape")
            await until(pilot, lambda: replies(app)[-1] == STOPPED_STAYS)
            assert "resets the board" in replies(app)[0]
            assert len(app.conversation.chat.turns) == 1

        run(app, body)


class TestTheKeyOfTheStop:
    def test_the_box_names_esc_only_while_an_answer_runs(self) -> None:
        session = Slow()
        app = ChatApp(session)

        async def body(pilot) -> None:
            assert border(app) == "↵ send"
            await working(pilot, session)
            assert border(app) == "esc stop"
            await pilot.press("escape")
            assert border(app) == "↵ send"
            await ask(app, pilot, "and then?", 2)
            assert border(app) == "↵ send"

        run(app, body)

    def test_vim_goes_to_the_normal_mode_first(self) -> None:
        session = with_keymap(Slow(), VIM)
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session)
            assert border(app) == "esc esc stop"
            await pilot.press("escape")
            assert app.modes.normal
            assert app.answering
            assert border(app) == "esc stop"
            await pilot.press("escape")
            assert not app.answering
            await pilot.press("escape")
            assert app.is_running

        run(app, body)

    def test_a_question_during_an_answer_stays_in_the_field(self) -> None:
        session = Slow()
        app = ChatApp(session)
        said: list[str] = []
        app.notify = lambda message, **_kw: said.append(message)  # type: ignore[method-assign]

        async def body(pilot) -> None:
            await working(pilot, session)
            field = app.query_one("#question", QuestionField)
            field.value = "and then?"
            await pilot.press("enter")
            assert field.value == "and then?"
            assert said == [WAIT]
            assert app.answering
            await pilot.press("escape")

        run(app, body)


def view(app: ChatApp) -> VerticalScroll:
    return app.query_one("#messages", VerticalScroll)


def top_of(app: ChatApp, text: str) -> int:
    """Return how many rows the line *text* stands below the top of the pane."""
    for widget in app.query("#turns .question, #turns MarkdownBlock"):
        if text in str(widget.render()):
            return widget.region.y - view(app).content_region.y
    raise AssertionError(f"no {text!r}")


class TestAReplyFromItsFirstLine:
    """A long answer showed its last lines, and its start stood above the pane."""

    def test_a_long_answer_shows_from_its_question(self) -> None:
        session = Slow(slow=0)
        app = ChatApp(session)

        async def body(pilot) -> None:
            await ask(app, pilot, "first?", 1)
            session.text = LONG
            await ask(app, pilot, "second?", 2)
            await pilot.pause()
            await until(pilot, lambda: top_of(app, "second?") == 0)
            assert 0 < top_of(app, "Line 0 of") < view(app).size.height
            assert view(app).scroll_y < view(app).max_scroll_y

        run(app, body)

    def test_a_long_answer_that_streams_stays_at_its_first_line(self) -> None:
        session = Slow("A short start.", LONG, "The end.")
        app = ChatApp(session)

        async def body(pilot) -> None:
            await working(pilot, session)
            await pilot.pause()
            await until(pilot, lambda: top_of(app, "why?") == 0)
            assert top_of(app, "A short start.") > 0
            assert view(app).scroll_y < view(app).max_scroll_y
            # The stop moves nothing that the person reads.
            await pilot.press("escape")
            await until(pilot, lambda: STOPPED in replies(app)[-1])
            await until(pilot, lambda: top_of(app, "why?") == 0)

        run(app, body)

    def test_the_next_block_can_come_before_the_box_is_laid_out(self) -> None:
        """The place of one block used up the wait of the next one."""
        session = Slow(slow=0)
        app = ChatApp(session)

        async def body(pilot) -> None:
            for n in range(3):
                await ask(app, pilot, f"question {n}?", n + 1)
            box = app.query_one("#messages", Replies)
            question = app.query(".question")[-2].parent
            last = app.query(Markdown).last()
            first = box.hold()
            box.show_reply(question, first)
            second = box.hold()
            # The box is laid out for the first block, and the next one grows.
            await pilot.pause()
            await last.update(LONG)
            box.show_reply(question, second)
            await pilot.pause()
            await until(pilot, lambda: top_of(app, "question 2?") == 0)

        run(app, body)

    def test_a_reply_that_is_gone_moves_nothing(self) -> None:
        session = Slow(slow=0)
        app = ChatApp(session)

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            box = app.query_one("#messages", Replies)
            question = app.query(".question").first()
            hold = box.hold()
            box.show_reply(question, hold)
            app.action_new_chat()
            await pilot.pause()
            assert box.scroll_y == 0
            session.text = LONG
            await ask(app, pilot, "and then?", 1)
            await pilot.pause()
            await until(pilot, lambda: top_of(app, "and then?") == 0)

        run(app, body)

    def test_a_short_answer_shows_whole(self) -> None:
        session = Slow(slow=0)
        app = ChatApp(session)

        async def body(pilot) -> None:
            for n in range(12):
                await ask(app, pilot, f"question {n}?", n + 1)
            await until(pilot, lambda: top_of(app, "question 11?") > 0)
            assert view(app).max_scroll_y > 0
            await until(pilot, lambda: view(app).scroll_y == view(app).max_scroll_y)

        run(app, body)

    def test_a_question_taller_than_a_third_shows_its_end(self) -> None:
        session = Slow(slow=0)
        session.text = LONG
        app = ChatApp(session)

        async def body(pilot) -> None:
            asked = "\n".join(f"log line {n}" for n in range(40))
            await ask(app, pilot, asked, 1)
            await pilot.pause()
            box = view(app)
            reply = app.query(Markdown).last()
            third = box.size.height // 3
            await until(pilot, lambda: reply.region.y - box.content_region.y == third)

        run(app, body)

    def test_a_person_who_scrolled_up_keeps_the_place(self) -> None:
        session = Slow(slow=0)
        app = ChatApp(session)

        async def body(pilot) -> None:
            for n in range(8):
                await ask(app, pilot, f"question {n}?", n + 1)
            gate = threading.Event()
            answer = session.ask

            def gated(question: str, **kw) -> Answer:
                assert gate.wait(PATIENCE)
                return answer(question, **kw)

            session.ask = gated  # type: ignore[method-assign]
            session.text = LONG
            app.query_one("#question", QuestionField).value = "long?"
            await pilot.press("enter")
            await pilot.pause()
            view(app).scroll_to(y=2, animate=False)
            await until(pilot, lambda: view(app).scroll_y == 2)
            gate.set()
            await until(pilot, lambda: not app.answering)
            assert view(app).scroll_y == 2

        run(app, body)

    def test_a_retry_in_place_of_a_long_answer_shows_from_its_question(self) -> None:
        """The answer that goes stood above, and its rows moved the new one."""
        session = Slow(slow=0)
        session.text = LONG
        app = ChatApp(session)

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            app.query_one("#question", QuestionField).value = "/retry"
            await pilot.press("enter")
            await until(pilot, lambda: not app.answering and len(replies(app)) == 1)
            await until(pilot, lambda: top_of(app, "why?") == 0)

        run(app, body)

    def test_the_end_follows_again_after_the_person_went_there(self) -> None:
        session = Slow(slow=0)
        session.text = LONG
        app = ChatApp(session)

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            await pilot.pause()
            app.action_bottom()
            await pilot.pause()
            last = app.query(Markdown).last()
            before = view(app).max_scroll_y
            await last.update(last.source + "\n\nMore text." * 10)
            await until(pilot, lambda: view(app).max_scroll_y > before)
            await until(pilot, lambda: view(app).scroll_y == view(app).max_scroll_y)

        run(app, body)


class TestPageKeys:
    """The replies scrolled only after Tab took the focus out of the field."""

    @pytest.mark.parametrize("settings", [Settings(), VIM])
    def test_page_up_and_down_scroll_the_replies(self, settings: Settings) -> None:
        session = with_keymap(Slow(slow=0), settings)
        session.text = LONG
        app = ChatApp(session)

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            await pilot.pause()
            assert app.focused is app.query_one("#question")
            page = view(app).size.height
            await pilot.press("pagedown")
            await until(pilot, lambda: view(app).scroll_y == page)
            if settings is VIM:
                await pilot.press("escape")
            await pilot.press("pageup")
            await until(pilot, lambda: view(app).scroll_y == 0)

        run(app, body)

    def test_a_small_field_of_several_lines_moves_its_cursor_first(self) -> None:
        session = Slow(slow=0)
        session.text = LONG
        app = ChatApp(session)

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            await pilot.pause()
            field = app.query_one("#question", QuestionField)
            field.value = "one\ntwo"
            field.cursor_position = 0
            await pilot.press("pagedown")
            assert field.cursor_location[0] == 1
            assert view(app).scroll_y == 0
            await pilot.press("pagedown")
            await until(pilot, lambda: view(app).scroll_y > 0)

        run(app, body)

    def test_a_large_field_keeps_the_keys(self) -> None:
        session = Slow(slow=0)
        session.text = LONG
        app = ChatApp(session)

        async def body(pilot) -> None:
            await ask(app, pilot, "why?", 1)
            app.action_large()
            await pilot.pause()
            before = view(app).scroll_y
            await pilot.press("pagedown", "pageup")
            assert view(app).scroll_y == before

        run(app, body)

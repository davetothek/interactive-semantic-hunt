"""Test the stop of an answer in the window, and where a reply shows."""

import asyncio
import json
import os
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from nicegui import app as served
from nicegui.testing.user import User
from nicegui.timer import Timer

from ish.adapters.chat_store import ChatFolder
from ish.application.answer import Answer, AnswerBlock, AnswerPart
from ish.interfaces.busy import STEP_LOG_SECONDS
from ish.interfaces.conversation import STOPPED, STOPPED_STAYS, WAIT
from ish.interfaces.gui import app, chat
from ish.settings import Settings
from tests.unit.interfaces.gui.test_app import (
    FakeSession,
    answered,
    chunk,
    sent,
    simulate,
)
from tests.unit.interfaces.gui.test_chat import composer_key, press

PATIENCE = 60.0
NODE = shutil.which("node")


class Slow:
    """Answers that work until a stop ends them, *slow* of them.

    An answer gives each of *blocks* first, and *then* after ``more``. With
    *lingers*, its thread ends only after ``release``, as a call that no stop
    can end does.
    """

    def __init__(
        self, *blocks: str, slow: int = 1, lingers: bool = False, then: str = ""
    ) -> None:
        self.blocks = blocks
        self.then = then
        self.more = threading.Event()
        self.wrote = threading.Event()
        self.slow = slow
        self.lingers = lingers
        self.works = threading.Event()
        self.release = threading.Event()
        self.asked: list[str] = []
        self.late: list[BaseException] = []
        self.quick = answered([chunk("alpha")])

    def __call__(self, question: str, *, reading: Any = None, **kw: Any) -> Answer:
        self.asked.append(question)
        if self.slow == 0:
            return self.quick(question, **kw)
        self.slow -= 1
        for text in self.blocks:
            kw["on_block"](self._block(text))
        ended = threading.Event()
        with reading.stop.ends(ended.set):
            self.works.set()
            if self.then:
                assert self.more.wait(PATIENCE)
                kw["on_block"](self._block(self.then))
                self.wrote.set()
            assert ended.wait(PATIENCE)
            try:
                kw["on_block"](self._block("It is late."))
            except BaseException as exc:
                self.late.append(exc)
            if self.lingers:
                assert self.release.wait(PATIENCE)
        raise AssertionError("the answer went on")

    @staticmethod
    def _block(text: str) -> AnswerBlock:
        return AnswerBlock("prose", parts=(AnswerPart(text, (chunk("alpha"),)),))


async def until(true: Callable[[], bool]) -> None:
    """Wait until *true* holds."""
    for _ in range(3000):
        if true():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("it never came")


def session_of(answer: Slow, **settings: Any) -> FakeSession:
    session = FakeSession(settings=Settings(**settings))
    session.answer = answer
    return session


async def working(user: User, window: app.Window, answer: Slow, line: str) -> None:
    """Send *line* with Enter, and wait until the model works on it."""
    window.tabs.set_value("chat")
    answer.works.clear()
    window.chat_view.question.set_value(line)
    composer_key(user, send=True)
    await until(answer.works.is_set)


def button(window: app.Window) -> tuple[str, str, str]:
    """Return the icon and the name of the button of the question, and its hint."""
    props = window.chat_view.send_button.props
    assert props["title"] == props["aria-label"]
    return props["icon"], props["title"], window.chat_view.send_hint.text


def replies(window: app.Window) -> list[str]:
    """Return the HTML of each reply of the chat, oldest first."""
    shown = window.chat_view.messages.descendants()
    return [each.content for each in shown if "reply" in each._markers]


def turns(window: app.Window) -> list[str]:
    conversation = window.chat_view.conversation
    assert conversation is not None
    return [turn.question for turn in conversation.chat.turns]


class HeldTick:
    """Hold the ticks of the step log, as a busy loop does.

    A tick is a task of its own, so it can begin before a reply shows and
    draw after it.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.holds = False
        self.waits = asyncio.Event()
        self.go = asyncio.Event()
        self.ended = asyncio.Event()
        invoke = Timer._invoke_callback

        async def held(timer: Timer) -> None:
            if not self.holds or timer.interval != STEP_LOG_SECONDS:
                await invoke(timer)
                return
            self.waits.set()
            try:
                await self.go.wait()
                await invoke(timer)
            finally:
                self.ended.set()

        monkeypatch.setattr(Timer, "_invoke_callback", held)


class TestATickOfTheStepLog:
    """A tick that began before the text drew the steps over it."""

    def test_it_leaves_the_first_block(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        answer = Slow(then="The first block.")

        async def test(user: User, window: app.Window) -> None:
            tick = HeldTick(monkeypatch)
            await working(user, window, answer, "why?")
            tick.holds = True
            await until(tick.waits.is_set)
            answer.more.set()
            await until(lambda: "The first block." in replies(window)[-1])
            tick.go.set()
            await until(tick.ended.is_set)
            assert "The first block." in replies(window)[-1]
            window.chat_view.stop_answer()
            await until(lambda: STOPPED in replies(window)[-1])

        simulate(session_of(answer), test, tmp_path)

    def test_it_leaves_an_answer_that_came_in_one_piece(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        come = threading.Event()
        works = threading.Event()
        quick = answered([chunk("alpha")])

        def answer(question: str, **kw: Any) -> Answer:
            works.set()
            assert come.wait(PATIENCE)
            kw.pop("on_block")
            return quick(question, **kw)

        session = FakeSession()
        session.answer = answer

        async def test(user: User, window: app.Window) -> None:
            tick = HeldTick(monkeypatch)
            window.tabs.set_value("chat")
            window.chat_view.question.set_value("why?")
            composer_key(user, send=True)
            await until(works.is_set)
            tick.holds = True
            await until(tick.waits.is_set)
            come.set()
            await until(lambda: "resets the chip" in replies(window)[-1])
            tick.go.set()
            await until(tick.ended.is_set)
            assert "resets the chip" in replies(window)[-1]

        simulate(session, test, tmp_path)


class TestStop:
    """Nothing in the window ended an answer, and its model worked on."""

    @pytest.mark.parametrize("way", ["button", "field", "page", "send"])
    def test_a_stop_ends_the_answer_and_keeps_what_it_showed(
        self, tmp_path: Path, way: str
    ) -> None:
        answer = Slow("The first block.")

        async def test(user: User, window: app.Window) -> None:
            assert button(window) == chat.SEND
            await working(user, window, answer, "why?")
            assert button(window) == chat.STOP
            await until(lambda: "The first block." in replies(window)[-1])
            if way == "button":
                user.find(marker="send").click()
            elif way == "field":
                composer_key(user, escape=True, list=False, inserts=False)
            elif way == "page":
                press(user, "Escape")
            else:
                user.find(marker="send").trigger("keydown.esc")
            assert button(window) == chat.SEND
            await until(lambda: STOPPED in replies(window)[-1])
            shown = replies(window)[-1]
            assert shown.index("The first block.") < shown.index(STOPPED)
            await until(lambda: bool(answer.late))
            assert "late" not in replies(window)[-1]
            assert turns(window) == []
            await sent(window, "and then?")
            assert "resets the chip" in replies(window)[-1]
            assert turns(window) == ["and then?"]
            assert button(window) == chat.SEND

        simulate(session_of(answer), test, tmp_path)

    def test_a_double_click_on_send_stops_nothing(self, tmp_path: Path) -> None:
        """The second click came as a click on Stop."""
        answer = Slow()

        async def test(user: User, window: app.Window) -> None:
            window.tabs.set_value("chat")
            window.chat_view.question.set_value("why?")
            send = user.find(marker="send")
            send.trigger("click", {"detail": 1})
            await until(answer.works.is_set)
            assert button(window) == chat.STOP
            for count in (2, 3):
                send.trigger("click", {"detail": count})
                assert button(window) == chat.STOP
            # The browser counts from one again after a pause.
            window.chat_view.question.set_value("a draft")
            send.trigger("click", {"detail": 1})
            assert button(window) == chat.SEND
            # A double click on Stop does not send the draft either.
            send.trigger("click", {"detail": 2})
            await until(lambda: STOPPED in replies(window)[-1])
            assert window.chat_view.question.value == "a draft"
            assert answer.asked == ["why?"]

        simulate(session_of(answer), test, tmp_path)

    def test_a_block_that_waits_on_the_loop_stays_off_the_screen(
        self, tmp_path: Path
    ) -> None:
        """The thread wrote it before the stop, and the loop runs it after."""
        answer = Slow("The first block.", then="The block that waits.")

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "why?")
            await until(lambda: "The first block." in replies(window)[-1])
            # Hold the loop, so the block waits on it until after the stop.
            answer.more.set()
            assert answer.wrote.wait(PATIENCE)
            window.chat_view.stop_answer()
            await until(lambda: STOPPED in replies(window)[-1])
            assert "The first block." in replies(window)[-1]
            assert "The block that waits." not in replies(window)[-1]

        simulate(session_of(answer), test, tmp_path)

    def test_esc_of_the_insert_mode_stops_nothing(self, tmp_path: Path) -> None:
        answer = Slow()

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "why?")
            composer_key(user, escape=True, list=False, inserts=True)
            assert button(window) == chat.STOP
            composer_key(user, escape=True, list=False, inserts=False)
            assert button(window) == chat.SEND

        simulate(session_of(answer, gui_keymap="vim"), test, tmp_path)

    def test_the_browser_says_which_esc_it_is(self) -> None:
        """The mode is read before the key changes it."""
        script = chat.COMPOSER_KEYS_SCRIPT
        assert script.index("const inserts") < script.index("ishField.key(")
        assert "emit({escape: true, list: open, inserts})" in script

    def test_a_second_stop_does_no_harm(self, tmp_path: Path) -> None:
        answer = Slow()

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "why?")
            window.chat_view.question.set_value("a draft")
            for _ in range(2):
                composer_key(user, escape=True, list=False, inserts=False)
            await until(lambda: STOPPED in replies(window)[-1])
            assert window.chat_view.question.value == "a draft"
            assert button(window) == chat.SEND

        simulate(session_of(answer), test, tmp_path)

    def test_a_stop_that_comes_too_late_leaves_the_answer(self, tmp_path: Path) -> None:
        answer = Slow(slow=0)

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "why?")
            view = window.chat_view
            view._runs(chat.RunningReply(chat.Stop()))
            view.stop_answer()
            assert button(window) == chat.STOP
            assert "resets the chip" in replies(window)[-1]

        simulate(session_of(answer), test, tmp_path)

    def test_the_end_of_the_window_stops_each_answer(self, tmp_path: Path) -> None:
        """The answer of a chat that the view left runs on too."""
        answer = Slow(slow=1)

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "why?")
            window.chat_view.new_chat()
            assert button(window) == chat.SEND
            window.chat_view.close()
            await until(lambda: bool(answer.late))
            await until(lambda: not window.chat_view._stops)

        simulate(session_of(answer), test, tmp_path)

    def test_the_server_of_the_window_stops_them_as_it_ends(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The model has a process of its own, which outlived the window."""
        hooks: list[Callable[[], None]] = []
        ended: list[str] = []
        monkeypatch.setattr(app.ui, "run", lambda root, **kw: None)
        monkeypatch.setattr(served, "on_shutdown", hooks.append)
        monkeypatch.setattr(served, "add_middleware", lambda *_args, **_kw: None)
        monkeypatch.setattr(app, "close_windows", lambda: ended.append("window"))
        monkeypatch.setattr(
            chat.ChatView, "close", lambda _view: ended.append("answers")
        )
        app.run(FakeSession(), config_path=tmp_path / "c.toml", native=True)
        (hook,) = hooks
        hook()
        assert ended == ["answers", "window"]


class TestTheNextQuestion:
    def test_a_question_during_an_answer_stays_in_the_field(
        self, tmp_path: Path
    ) -> None:
        """It waited for the thread with no word, and its text was gone."""
        answer = Slow()

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "why?")
            with user:
                await sent(window, "and then?")
                assert window.chat_view.question.value == "and then?"
                assert user.notify.messages == [WAIT]
                await window.chat_view.ask_text("from Search")
            assert user.notify.messages == [WAIT, WAIT]
            assert window.chat_view.question.value == "and then?"
            window.chat_view.stop_answer()
            await until(lambda: bool(answer.late))
            assert answer.asked == ["why?"]

        simulate(session_of(answer), test, tmp_path)

    def test_it_waits_for_the_thread_and_gets_its_own_answer(
        self, tmp_path: Path
    ) -> None:
        answer = Slow("The first block.", lingers=True)

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "first?")
            window.chat_view.stop_answer()
            window.chat_view.question.set_value("second?")
            composer_key(user, send=True)
            await until(lambda: len(replies(window)) == 2)
            assert STOPPED in replies(window)[0]
            assert button(window) == chat.STOP
            answer.release.set()
            await until(lambda: button(window) == chat.SEND)
            assert "resets the chip" in replies(window)[1]
            assert "resets" not in replies(window)[0]
            assert turns(window) == ["second?"]

        simulate(session_of(answer), test, tmp_path)

    @pytest.mark.parametrize("line", ["/retry", "/edit"])
    def test_a_command_that_answers_stays_in_the_field(
        self, tmp_path: Path, line: str
    ) -> None:
        answer = Slow(slow=0)

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "first?")
            answer.slow = 1
            await working(user, window, answer, "second?")
            with user:
                await sent(window, line)
            assert user.notify.messages == [WAIT]
            assert window.chat_view.question.value == line
            assert not window.chat_view.editing
            window.chat_view.stop_answer()
            await until(lambda: bool(answer.late))
            assert len(answer.asked) == 2

        simulate(session_of(answer), test, tmp_path)

    def test_a_command_that_starts_no_answer_works_during_one(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Each waited for the answer, which can take a minute."""
        monkeypatch.chdir(tmp_path)
        answer = Slow(slow=0)

        async def test(user: User, window: app.Window) -> None:
            view = window.chat_view
            await sent(window, "first?")
            answer.slow = 1
            await working(user, window, answer, "second?")
            assert view.conversation is not None
            chat_now = view.conversation.chat
            with user:
                await sent(window, "/pin 1")
                assert chat_now.pins == (chunk("alpha"),)
                await sent(window, "/unpin")
                assert chat_now.pins == ()
                await sent(window, "/why")
                await user.should_see("The last answer read no source.", marker="why")
                await sent(window, "/type code")
                assert chat_now.filters.type == ("code",)
                await sent(window, "/label api")
                assert chat_now.filters.label == ("api",)
                await sent(window, "/under src")
                assert chat_now.filters.under == "src"
                await sent(window, "/model haiku")
                assert chat_now.model == "haiku"
                await sent(window, "/export chat.md")
                assert (tmp_path / "chat.md").read_text().startswith("# first?\n")
                await sent(window, "/nothing")
            assert WAIT not in user.notify.messages
            assert view.question.value == ""
            # The answer runs on, and Stop still ends it.
            assert button(window) == chat.STOP
            view.stop_answer()
            await until(lambda: STOPPED in replies(window)[-1])
            assert len(answer.asked) == 2
            assert turns(window) == ["first?"]

        simulate(session_of(answer), test, tmp_path)

    def test_a_fork_leaves_the_answer_to_its_own_chat(self, tmp_path: Path) -> None:
        answer = Slow(slow=0)
        session = session_of(answer)
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store  # type: ignore[method-assign]

        async def test(user: User, window: app.Window) -> None:
            await sent(window, "first?")
            answer.slow = 1
            await working(user, window, answer, "second?")
            left = window.chat_view.conversation
            with user:
                await sent(window, "/fork 1")
            assert window.chat_view.conversation is not left
            assert [turn.question for turn in window.chat_view.turns] == ["first?"]
            assert not answer.late
            window.chat_view.close()
            await until(lambda: not window.chat_view._stops)

        simulate(session, test, tmp_path)

    def test_a_new_chat_waits_for_no_answer(self, tmp_path: Path) -> None:
        answer = Slow()

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "why?")
            left = window.chat_view.conversation
            await sent(window, "/new")
            assert window.chat_view.conversation is not left
            assert button(window) == chat.SEND
            window.chat_view.close()

        simulate(session_of(answer), test, tmp_path)

    def test_a_new_chat_right_after_a_stop_shows_nothing_of_it(
        self, tmp_path: Path
    ) -> None:
        answer = Slow("The first block.")

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "why?")
            window.chat_view.stop_answer()
            window.chat_view.new_chat()
            await until(lambda: not window.chat_view._stops)
            assert not list(window.chat_view.messages)
            assert window.chat_view._failed_shown == []

        simulate(session_of(answer), test, tmp_path)

    def test_a_stop_in_a_chat_that_the_view_left_is_no_failure(
        self, tmp_path: Path, caplog
    ) -> None:
        answer = Slow()

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "why?")
            window.chat_view.new_chat()
            window.chat_view.close()
            await until(lambda: not window.chat_view._stops)
            assert answer.late
            assert not [r for r in caplog.records if "that you left" in r.message]

        simulate(session_of(answer), test, tmp_path)

    def test_a_change_of_the_index_leaves_the_first_question_on_the_view(
        self, tmp_path: Path
    ) -> None:
        answer = Slow()

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "why?")
            view = window.chat_view
            window.show_missing("This tree has no index yet.")
            assert (view.messages.visible, view.hello.visible) == (True, False)
            view.stop_answer()
            await until(lambda: not view._stops)

        simulate(session_of(answer), test, tmp_path)

    def test_retry_takes_the_place_of_the_stopped_reply(self, tmp_path: Path) -> None:
        answer = Slow("The first block.")

        async def test(user: User, window: app.Window) -> None:
            await working(user, window, answer, "why?")
            window.chat_view.stop_answer()
            await until(lambda: STOPPED in replies(window)[-1])
            await sent(window, "/retry")
            assert len(replies(window)) == 1
            assert "resets the chip" in replies(window)[0]
            assert answer.asked == ["why?", "why?"]
            # A stopped retry of an answer leaves that answer.
            answer.slow = 1
            await working(user, window, answer, "/retry")
            window.chat_view.stop_answer()
            await until(lambda: STOPPED_STAYS in replies(window)[-1])
            assert "resets the chip" in replies(window)[0]
            assert turns(window) == ["why?"]

        simulate(session_of(answer), test, tmp_path)


# A box of 600 pixels with a question and its reply. The box keeps its scroll
# within its content, and each change of the place runs the scroll event.
FAKE_CHAT = """
const box = {
  dataset: {}, clientHeight: 600, scrollHeight: 0, at: 0, hears: [],
  addEventListener(_name, does) { this.hears.push(does); },
  getBoundingClientRect() { return {top: 100}; },
  get scrollTop() { return this.at; },
  set scrollTop(to) {
    this.at = Math.max(0, Math.min(to, this.scrollHeight - this.clientHeight));
    for (const does of this.hears) does();
  },
};
const asked = {top: 0, height: 40, getBoundingClientRect() {
  return {top: 100 + this.top - box.at, height: this.height};
}};
const requestAnimationFrame = (does) => does();
const getHtmlElement = (id) => ({1: box, 2: asked})[id];
const send = () => SEND;
const reply = () => REPLY;
const size = () => SIZE;
const out = [];
"""


# A run of CI fails without node, so no run of CI skips the JavaScript.
@pytest.mark.skipif(
    NODE is None and not os.environ.get("CI"),
    reason="node is not on PATH to run the script",
)
class TestAReplyFromItsFirstLine:
    """A long answer showed its last lines, and its start stood above the box."""

    @staticmethod
    def _places(script: str) -> list[int]:
        def call(always: str, asked: str) -> str:
            code = chat.FOLLOW_SCRIPT.replace("ID", "1").replace("ALWAYS", always)
            return "{" + code.replace("ASKED", asked) + "}"

        page = (
            FAKE_CHAT.replace("=> SEND", "=> " + call("true", "0"))
            .replace("=> REPLY", "=> " + call("false", "2"))
            .replace("=> SIZE", "=> " + call("false", "0"))
        )
        program = page + script + "\nconsole.log(JSON.stringify(out));"
        done = subprocess.run(
            [str(NODE), "-e", program], capture_output=True, text=True, check=True
        )
        return json.loads(done.stdout)

    def test_a_long_answer_shows_from_its_question(self) -> None:
        found = self._places("""
box.scrollHeight = 1000; asked.top = 940;
send(); out.push(box.at);
box.scrollHeight = 1200; reply(); out.push(box.at);
box.scrollHeight = 3000; reply(); out.push(box.at);
box.scrollHeight = 5000; reply(); size(); out.push(box.at);
""")
        # The question goes to the end. A short start shows at the end too.
        assert found == [400, 600, 932, 932]

    def test_of_a_tall_question_the_end_shows(self) -> None:
        found = self._places("""
asked.top = 1000; asked.height = 900; box.scrollHeight = 4000;
send(); reply(); out.push(box.at);
""")
        assert found == [1000 + 900 - 200]

    def test_a_person_who_scrolled_up_keeps_the_place(self) -> None:
        found = self._places("""
asked.top = 940; box.scrollHeight = 1000; send();
box.scrollTop = 100;
box.scrollHeight = 3000; reply(); size(); out.push(box.at);
""")
        assert found == [100]

    def test_a_person_who_went_to_the_end_follows_it(self) -> None:
        found = self._places("""
asked.top = 940; box.scrollHeight = 3000; send(); reply(); out.push(box.at);
box.scrollTop = 2400;
box.scrollHeight = 3500; reply(); out.push(box.at);
box.scrollHeight = 4000; size(); out.push(box.at);
box.scrollTop = 1500;
box.scrollHeight = 4500; reply(); out.push(box.at);
asked.top = 4460; send(); out.push(box.at);
box.scrollHeight = 9000; reply(); out.push(box.at);
""")
        assert found == [932, 2900, 3400, 1500, 3900, 4452]

    def test_a_reply_before_the_scroll_event_shows_from_its_question(self) -> None:
        """A browser tells of a scroll at its next frame, after a fast reply came.

        The end is then far from the place where the question was put, and no
        person scrolled.
        """
        found = self._places("""
asked.top = 20; box.scrollHeight = 700; send();
asked.top = 640;
const hears = box.hears;
box.hears = [];
send(); out.push(box.at);
box.scrollHeight = 1300;
for (const does of hears) does();
box.hears = hears;
reply(); out.push(box.at);
box.scrollTop = 50;
box.scrollHeight = 2000; reply(); out.push(box.at);
""")
        assert found == [100, 632, 50]

    def test_a_person_who_went_back_to_an_old_end_keeps_the_place(self) -> None:
        """The page took the place where it last put the box for its own scroll."""
        found = self._places("""
box.scrollHeight = 1000; send();
box.scrollHeight = 1100; size(); out.push(box.at);
box.scrollTop = 400; box.scrollHeight = 1500;
box.scrollTop = 500; box.scrollHeight = 1550; size(); out.push(box.at);
""")
        assert found == [500, 500]

    def test_a_fast_reply_shows_from_a_question_sent_from_far_up(self) -> None:
        """The person had left the end, and the question goes back to it."""
        found = self._places("""
box.scrollHeight = 3000; send(); box.scrollTop = 500; out.push(box.at);
box.hears = [];
asked.top = 3010; box.scrollHeight = 3040; send();
box.scrollHeight = 3700; reply(); out.push(box.at);
""")
        assert found == [500, 3002]

    def test_a_chat_that_fits_scrolls_nothing(self) -> None:
        found = self._places("""
box.scrollHeight = 600; send(); reply(); out.push(box.at);
""")
        assert found == [0]

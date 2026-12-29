"""Test the one decision of what a stop does to a chat, for every front end."""

import threading
from collections.abc import Callable

import pytest

from ish.adapters.chat_store import ChatFolder
from ish.application.answer import (
    SEARCHING,
    Answer,
    AnswerBlock,
    AnswerPart,
    AnswerStep,
)
from ish.application.chat import Reading
from ish.application.filters import Filters
from ish.domain.stop import Stopped
from ish.interfaces.conversation import (
    AGAIN,
    REPLACE,
    SAME,
    STOPPED,
    STOPPED_STAYS,
    WAIT,
    Conversation,
    asks,
    retried_question,
    standing,
)
from tests.unit.interfaces.test_conversation import WATCHDOG, Session

PATIENCE = 60.0


def _block(text: str) -> AnswerBlock:
    return AnswerBlock("prose", parts=(AnswerPart(text, (WATCHDOG,)),))


class Slow(Session):
    """A session that a test stops in the middle of an answer."""

    def __init__(self) -> None:
        super().__init__()
        # Called while the next answer runs.
        self.during: Callable[[dict], None] | None = None

    def ask(self, question: str, **given) -> Answer:
        during, self.during = self.during, None
        if during is not None:
            during(given)
        return super().ask(question, **given)


class TestTheTexts:
    def test_every_front_end_says_the_same(self) -> None:
        assert STOPPED == "Stopped. /retry asks it again."
        assert WAIT == "Wait for the reply to finish."


class TestStop:
    def test_nothing_runs_so_nothing_stops(self) -> None:
        conversation = Conversation(Slow())
        assert conversation.stop() == ""
        conversation.reply("why")
        assert conversation.stop() == ""

    def test_the_stopped_question_is_no_turn_and_retry_asks_it(self, tmp_path) -> None:
        session = Slow()
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store
        conversation = Conversation(session)
        said: list[str] = []
        session.during = lambda given: said.append(conversation.stop())
        with pytest.raises(Stopped):
            conversation.reply("why")
        assert said == [STOPPED]
        assert conversation.chat.turns == ()
        assert store.chats() == []
        assert standing(conversation.chat) == AGAIN
        assert retried_question(conversation.chat) == "why"
        assert "resets" in conversation.retry().text
        (kept,) = store.chats()
        assert [turn.question for turn in kept.turns] == ["why"]

    @pytest.mark.parametrize(
        ("turn", "run"),
        [
            (REPLACE, lambda c, stop: c.retry(stop=stop)),
            (REPLACE, lambda c, stop: c.edit("other", stop=stop)),
            (SAME, lambda c, stop: c.more(stop=stop)),
        ],
    )
    def test_a_stop_in_place_of_the_last_answer_keeps_that_answer(
        self, turn: str, run
    ) -> None:
        session = Slow()
        conversation = Conversation(session)
        conversation.reply("why")
        before = conversation.chat.turns
        said: list[str] = []
        session.during = lambda given: said.append(conversation.stop())
        with pytest.raises(Stopped):
            run(conversation, conversation.begin("other", turn))
        assert said == [STOPPED_STAYS]
        assert conversation.chat.turns == before
        assert conversation.last_question() == "why"

    @pytest.mark.parametrize(
        ("run", "text"),
        [
            (lambda c: c.retry(), STOPPED_STAYS),
            (lambda c: c.edit("other"), STOPPED_STAYS),
            (lambda c: c.more(), STOPPED_STAYS),
            (lambda c: c.reply("other"), STOPPED),
        ],
    )
    def test_a_reply_that_got_no_handle_makes_its_own(self, run, text: str) -> None:
        session = Slow()
        conversation = Conversation(session)
        conversation.reply("why")
        said: list[str] = []
        session.during = lambda given: said.append(conversation.stop())
        with pytest.raises(Stopped):
            run(conversation)
        assert said == [text]

    def test_a_question_stopped_before_its_thread_runs_it_asks_nothing(self) -> None:
        """The thread can still end the question before."""
        session = Slow()
        conversation = Conversation(session)
        stop = conversation.begin("why")
        assert conversation.stop() == STOPPED
        assert retried_question(conversation.chat) == "why"
        with pytest.raises(Stopped):
            conversation.reply("why", stop=stop)
        assert session.asked == []

    def test_a_stop_after_the_answer_leaves_the_turn(self) -> None:
        """The answer is kept while the window still writes it on the screen."""
        session = Slow()
        conversation = Conversation(session)
        said: list[str] = []
        # The conversation asks for each cited text after the turn is kept.
        session.text_of = lambda chunk: said.append(conversation.stop())
        conversation.reply("why")
        assert said
        assert set(said) == {""}
        assert len(conversation.chat.turns) == 1

    def test_a_second_stop_says_nothing(self) -> None:
        conversation = Conversation(Slow())
        conversation.begin("why")
        assert conversation.stop() == STOPPED
        assert conversation.stop() == ""


class TestNothingLate:
    def test_a_block_and_a_step_after_the_stop_reach_nobody(self) -> None:
        session = Slow()
        conversation = Conversation(session)
        shown: list[str] = []
        steps: list[str] = []

        def during(given: dict) -> None:
            given["on_step"](AnswerStep(SEARCHING))
            given["on_block"](_block("The watchdog resets the board."))
            conversation.stop()
            for late in (
                lambda: given["on_step"](AnswerStep(SEARCHING)),
                lambda: given["on_block"](_block("It is late.")),
            ):
                with pytest.raises(Stopped):
                    late()

        session.during = during
        with pytest.raises(Stopped):
            conversation.reply("why", shown.append, steps.append)
        assert len(steps) == 1
        assert "resets" in shown[-1]
        assert "late" not in "".join(shown)

    def test_the_next_question_gets_its_own_answer(self) -> None:
        """The thread of the window runs one question after the other."""
        session = Slow()
        session.answers = ["The first.", "The second."]
        conversation = Conversation(session)
        works, ended = threading.Event(), threading.Event()

        def during(given: dict) -> None:
            works.set()
            assert ended.wait(PATIENCE)

        session.during = during
        replies: list[object] = []
        first = conversation.begin("first")

        def run() -> None:
            try:
                replies.append(conversation.reply("first", stop=first))
            except Stopped as exc:
                replies.append(exc)
            replies.append(conversation.reply("second", stop=second).text)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        assert works.wait(PATIENCE)
        assert conversation.stop() == STOPPED
        second = conversation.begin("second")
        ended.set()
        thread.join(PATIENCE)
        assert isinstance(replies[0], Stopped)
        assert "The second." in str(replies[1])
        assert [turn.question for turn in conversation.chat.turns] == ["second"]
        assert not conversation.chat.asks_again


class TestADeleteAfterAStop:
    def test_the_open_chat_deletes_before_its_thread_ends(self, tmp_path) -> None:
        session = Slow()
        store = ChatFolder(tmp_path / "chats")
        session.chat_store = lambda: store
        conversation = Conversation(session)
        conversation.reply("why")
        chat_id = conversation.chat.id

        def during(given: dict) -> None:
            with pytest.raises(ValueError, match="then delete the chat"):
                conversation.delete_chat(chat_id)
            conversation.stop()
            assert conversation.delete_chat(chat_id)

        session.during = during
        with pytest.raises(Stopped):
            conversation.reply("and?")
        assert store.chats() == []
        assert conversation.chat.turns == ()
        assert not conversation.chat.asks_again


class TestAFreshConversation:
    def test_a_new_chat_has_nothing_to_stop(self) -> None:
        """A window that leaves an answer to its own chat does not stop it."""
        conversation = Conversation(Slow())
        stop = conversation.begin("why")
        assert conversation.afresh().stop() == ""
        assert not stop.stopped


class TestACommandDuringAnAnswer:
    """A command that a person sends while an answer runs steers the next one."""

    def test_the_answer_keeps_what_it_started_with(self) -> None:
        session = Slow()
        conversation = Conversation(session)
        conversation.reply("first")
        read: list[Reading] = []

        def keep(given: dict) -> None:
            read.append(given["reading"])

        def steer() -> None:
            conversation.steer("/type", "code")
            conversation.steer("/model", "haiku")
            conversation.pin("1")

        for run in (
            lambda stop: conversation.reply("second", stop=stop),
            lambda stop: conversation.retry(stop=stop),
            lambda stop: conversation.edit("other", stop=stop),
            lambda stop: conversation.more(stop=stop),
        ):
            read.clear()
            stop = conversation.begin("second")
            # The thread can still end the question before.
            steer()
            session.during = keep
            reply = run(stop)
            assert read[0].filters == Filters()
            assert read[0].model == ""
            assert read[0].pinned == ()
            assert "not read" not in reply.usage
            # The next answer reads them.
            session.during = keep
            conversation.reply("next")
            assert read[1].filters.type == ("code",)
            assert read[1].model == "haiku"
            assert read[1].pinned == (WATCHDOG,)
            conversation.steer("/type")
            conversation.steer("/model", "sonnet")
            conversation.unpin()

    @pytest.mark.parametrize(
        ("line", "waits"),
        [
            ("why?", True),
            ("/retry", True),
            ("/edit", True),
            ("/more", True),
            ("/pin 1", False),
            ("/new", False),
            ("/fork 1", False),
            ("/nothing", False),
        ],
    )
    def test_a_line_that_starts_an_answer_waits(self, line: str, waits: bool) -> None:
        assert asks(line) is waits

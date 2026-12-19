"""Test the commands that steer a chat, as every chat front end runs them."""

from pathlib import Path

import pytest

from ish.application.answer import Answer, AnswerPart
from ish.application.chat import Chat
from ish.application.files import Files
from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat, StoredTurn
from ish.domain.chunk import Chunk
from ish.interfaces.conversation import (
    AGAIN,
    REPLACE,
    Conversation,
    command_of,
    filters_line,
    retried_question,
    standing,
    steer,
    taken,
)
from ish.interfaces.python.session import Reach
from ish.settings import Settings

WATCHDOG = Chunk(Path("docs/boot.md"), "", "section", "markdown", "Watchdog", 1, 3)


class Session:
    """Answer each question from one chunk, and record what each ask got."""

    place = "/tree"

    def __init__(self) -> None:
        self.settings = Settings()
        self.files = Files()
        self.asked: list[tuple[str, dict]] = []
        self.answers = ["The watchdog resets the board."]

    def prepare(self, brief: bool = False) -> None:
        pass

    def models(self) -> tuple[str, ...]:
        return ("sonnet", "haiku")

    def ask(self, question: str, *, brief: bool = False, reading=None, **kw) -> Answer:
        given = {k: v for k, v in kw.items() if k in ("lang", "type", "label", "under")}
        self.asked.append((question, {**given, "model": reading.model}))
        text = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return Answer(
            parts=(AnswerPart(text, (WATCHDOG,)),),
            covered=True,
            sources=(WATCHDOG,),
            model=reading.model or "sonnet",
            seconds=1.5,
            cost_usd=0.01,
        )

    def chat_store(self):
        return None

    def reach(self) -> Reach:
        return Reach()

    def query_for(self, question: str, history: str) -> str:
        return question

    def kind_of(self, chunk: Chunk) -> str:
        return "doc"

    def text_of(self, chunk: Chunk) -> str | None:
        return None


def _chat() -> Chat:
    return Conversation(Session()).chat


class TestSteer:
    """One function runs /model, /type, /label, and /under for every front end."""

    def test_model_alone_names_the_model_in_use_and_the_choices(self) -> None:
        assert steer(_chat(), "/model") == "Model: sonnet. Choices: sonnet, haiku."

    def test_model_with_a_name_chooses_it(self) -> None:
        chat = _chat()
        assert (
            steer(chat, "/model", " haiku ") == "Model: haiku. Choices: sonnet, haiku."
        )
        assert chat.model == "haiku"

    def test_a_filter_command_names_the_filters_and_alone_clears(self) -> None:
        chat = _chat()
        assert steer(chat, "/type", "doc") == "Filters: type:doc"
        assert steer(chat, "/under", "src/") == "Filters: type:doc under:src/"
        assert steer(chat, "/type") == "Filters: under:src/"
        assert steer(chat, "/under", "") == "Filters: none"

    def test_another_word_is_refused(self) -> None:
        with pytest.raises(ValueError, match="/lang is no command that steers"):
            steer(_chat(), "/lang", "cpp")

    def test_the_line_of_the_filters(self) -> None:
        assert filters_line(Filters()) == "Filters: none"
        assert filters_line(Filters(label=("hwe",))) == "Filters: label:hwe"

    def test_a_command_line_splits_at_its_first_space(self) -> None:
        assert command_of(" /under  src/a b ") == ("/under", "src/a b")
        assert command_of("/retry") == ("/retry", "")


class TestTaken:
    """A type, a label, or a path of the command line starts as a chat filter."""

    def test_the_chat_filters_leave_the_rest(self) -> None:
        filters, rest = taken(
            {"lang": ["cpp"], "type": ("doc",), "label": "hwe", "under": "src/"}
        )
        assert filters == Filters(under="src/", type=("doc",), label=("hwe",))
        assert rest == {"lang": ["cpp"]}

    def test_no_narrowing_and_empty_values_are_no_filter(self) -> None:
        assert taken(None) == (Filters(), {})
        assert taken({"type": "", "label": 3, "under": None}) == (Filters(), {})


class TestAConversationSteered:
    """The window and the GUI run the commands through Conversation."""

    def test_the_filters_of_the_chat_win_over_the_narrowing(self) -> None:
        session = Session()
        conversation = Conversation(
            session,
            narrowing=lambda: {"lang": ("cpp",), "type": ("code",)},
            filters=Filters(type=("doc",)),
        )
        conversation.reply("why")
        conversation.steer("/under", "src/")
        conversation.reply("and?")
        assert session.asked[0][1] == {"lang": ("cpp",), "type": ("doc",), "model": ""}
        assert session.asked[1][1]["under"] == "src/"

    def test_a_reply_says_what_its_turn_took_in_one_line(self) -> None:
        reply = Conversation(Session()).reply("why")
        assert reply.usage == "1.5 s · sonnet · read 1 chunk · $0.010"

    def test_timing_shows_the_table_in_place_of_the_line(self) -> None:
        session = Session()
        session.settings = Settings(timing=True)
        reply = Conversation(session).reply("why")
        assert reply.usage.splitlines()[-1].split() == [
            "total",
            "1.5",
            "s",
            "about",
            "$0.0100",
        ]

    def test_retry_and_edit_take_the_place_of_the_last_turn(self) -> None:
        session = Session()
        session.answers = ["First.", "Again.", "Edited."]
        conversation = Conversation(session)
        conversation.reply("what does the watchdog doo")
        again = conversation.retry()
        assert "Again." in again.text
        assert conversation.last_question() == "what does the watchdog doo"
        edited = conversation.edit("what does the watchdog do")
        assert "Edited." in edited.text
        assert [t.question for t in conversation.chat.turns] == [
            "what does the watchdog do"
        ]

    def test_retry_before_an_answer_says_so(self) -> None:
        with pytest.raises(LookupError, match="There is no answer yet"):
            Conversation(Session()).retry()

    def test_a_kept_chat_goes_on_with_the_model_and_the_filters(self) -> None:
        session = Session()
        conversation = Conversation(session, model="haiku")
        conversation.steer("/type", "doc")
        kept = StoredChat(
            "abc", "/tree", 1.0, 2.0, (StoredTurn("why", "It resets.", "It resets."),)
        )
        conversation.resume(kept)
        assert conversation.chat.id == "abc"
        assert conversation.chat.model == "haiku"
        assert conversation.chat.filters == Filters(type=("doc",))
        conversation.reply("and?")
        assert session.asked[0][1] == {"type": ("doc",), "model": "haiku"}

    def test_a_kept_chat_retries_its_last_question_as_a_new_turn(self) -> None:
        """Every front end opens a kept chat through start_chat() alike."""
        session = Session()
        session.answers = ["Again."]
        conversation = Conversation(session)
        kept = StoredChat(
            "abc", "/tree", 1.0, 2.0, (StoredTurn("why", "It resets.", "It resets."),)
        )
        conversation.resume(kept)
        assert standing(conversation.chat) == AGAIN
        assert retried_question(conversation.chat) == "why"
        again = conversation.retry()
        assert "Again." in again.text
        assert [t.question for t in conversation.chat.turns] == ["why"]
        assert standing(conversation.chat) == REPLACE

    def test_retried_question_names_the_command_with_no_question(self) -> None:
        assert retried_question(Conversation(Session()).chat) == "/retry"

    def test_the_store_keeps_the_new_turn_in_place_of_the_last(self, tmp_path) -> None:
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path / "chats")
        session = Session()
        session.answers = ["First.", "Second.", "Again."]
        session.chat_store = lambda: store
        conversation = Conversation(session)
        conversation.reply("why")
        conversation.reply("and?")
        conversation.retry()
        (kept,) = store.chats()
        assert [(t.question, t.said) for t in kept.turns] == [
            ("why", "First."),
            ("and?", "Again."),
        ]

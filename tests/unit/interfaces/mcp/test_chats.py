"""Test the chats of an MCP host: one turn in a call, continued by an id."""

from pathlib import Path
from typing import Any

import pytest

from ish.application.answer import Answer, AnswerPart
from ish.application.files import Files
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.interfaces.mcp.chats import MAX_CHATS, MORE_OF_A_KEPT_CHAT, Chats
from ish.interfaces.python.api import Reach
from ish.settings import Settings

WATCHDOG = Chunk(Path("docs/boot.md"), "", "section", "markdown", "Watchdog", 1, 3)


class Session:
    """Answer each question from one chunk, and record what was asked."""

    def __init__(self) -> None:
        self.settings = Settings()
        self.prepared: list[bool] = []
        self.asked: list[tuple[str, bool, dict[str, Any]]] = []
        self.failure: BaseException | None = None

    def prepare(self, brief: bool = False) -> None:
        self.prepared.append(brief)

    # No test keeps a chat unless it gives a store.
    place = "/tree"
    files = Files()

    def chat_store(self):
        return None

    def reach(self) -> Reach:
        return getattr(self, "reached", Reach())

    def query_for(self, question: str, history: str) -> str:
        return f"the watchdog: {question}"

    def ask(self, asked: str, *, brief: bool = False, reading=None, **given) -> Answer:
        if self.failure is not None:
            raise self.failure
        self.asked.append((asked, brief, given))
        part = AnswerPart("The watchdog resets the board.", (WATCHDOG,))
        return Answer(parts=(part,), covered=True, sources=(WATCHDOG,))


def ask(chats: Chats, session: Session, **call: Any) -> tuple[str, Any]:
    narrowing = call.pop("narrowing", {})
    return chats.turn(session, call, narrowing)


class TestATurn:
    def test_a_question_with_no_chat_starts_one(self) -> None:
        chats, session = Chats(), Session()
        named, turn = ask(chats, session, question="why does it reset?")
        assert len(named) == 12
        assert turn.question == "why does it reset?"
        assert turn.brief is False
        assert session.prepared == [False]
        assert len(chats) == 1

    def test_a_follow_up_is_read_in_the_light_of_the_chat(self) -> None:
        chats, session = Chats(), Session()
        named, _first = ask(chats, session, question="why does it reset?")
        again, turn = ask(chats, session, question="and after how long?", chat=named)
        assert again == named
        asked = session.asked[-1][0]
        assert "why does it reset?" in asked
        assert asked.endswith("Question: and after how long?")
        assert turn.searched == ("the watchdog: and after how long?",)
        # The models are built once for a chat, not at each turn.
        assert session.prepared == [False]

    def test_a_brief_chat_answers_in_short_until_more_asks(self) -> None:
        chats, session = Chats(), Session()
        named, short = ask(chats, session, question="why?", brief=True)
        assert short.brief is True
        assert session.prepared == [True]
        _same, full = ask(chats, session, more=True, chat=named)
        assert full.brief is False
        assert full.question == "why?"

    def test_the_filters_of_a_call_reach_the_search_of_that_turn(self) -> None:
        chats, session = Chats(), Session()
        narrowing = {"type": ("doc",), "turns": 2}
        named, _turn = ask(chats, session, question="why?", narrowing=narrowing)
        assert session.asked[-1][2] == {"type": ("doc",), "turns": 2}
        ask(chats, session, question="and then?", chat=named)
        assert session.asked[-1][2] == {}


class TestWhatIsRefused:
    def test_a_call_needs_a_question(self) -> None:
        with pytest.raises(ValueError, match="'question' argument is required"):
            ask(Chats(), Session(), question="  ")

    def test_more_needs_the_chat_it_is_about(self) -> None:
        with pytest.raises(ValueError, match="'more' needs the 'chat'"):
            ask(Chats(), Session(), more=True)

    def test_a_chat_that_is_not_open_is_named(self) -> None:
        with pytest.raises(ValueError, match="No chat 'gone' is open"):
            ask(Chats(), Session(), question="why?", chat="gone")

    def test_a_chat_stays_with_its_tree(self) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?")
        with pytest.raises(ValueError, match="is about another tree"):
            ask(chats, Session(), question="and here?", chat=named)
        # The refusal leaves the chat open for its own tree.
        ask(chats, session, question="and then?", chat=named)

    def test_a_first_question_that_fails_opens_no_chat(self) -> None:
        chats, session = Chats(), Session()
        session.failure = LanguageModelError("No language model is set.")
        with pytest.raises(LanguageModelError):
            ask(chats, session, question="why?")
        assert len(chats) == 0


class TestTheBound:
    """A host that never ends a chat cannot grow the process without a bound."""

    def test_the_chat_used_longest_ago_goes(self) -> None:
        chats, session = Chats(), Session()
        names = [ask(chats, session, question="why?")[0] for _ in range(MAX_CHATS)]
        # A turn makes the first chat the one used last.
        ask(chats, session, question="and then?", chat=names[0])
        ask(chats, session, question="one more chat")
        assert len(chats) == MAX_CHATS
        ask(chats, session, question="still here?", chat=names[0])
        with pytest.raises(ValueError, match="is open"):
            ask(chats, session, question="gone?", chat=names[1])

    def test_closing_forgets_every_chat(self) -> None:
        chats, session = Chats(), Session()
        named, _turn = ask(chats, session, question="why?")
        chats.close()
        assert len(chats) == 0
        with pytest.raises(ValueError, match="is open"):
            ask(chats, session, question="and then?", chat=named)


class TestAKeptChat:
    def test_a_kept_chat_opened_past_the_bound_lets_the_oldest_go(
        self, tmp_path
    ) -> None:
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store
        chats = Chats()
        first, _turn = ask(chats, session, question="why does it reset?")
        for _ in range(MAX_CHATS - 1):
            ask(chats, session, question="and again?")
        chats.close()
        for _ in range(MAX_CHATS):
            ask(chats, session, question="another?")
        named, turn = ask(chats, session, question="and then?", chat=first)
        assert named == first
        assert len(chats) == MAX_CHATS
        assert "Q: why does it reset?" in session.asked[-1][0]

    def test_more_of_a_kept_chat_before_it_answers_names_no_slash_command(
        self, tmp_path
    ) -> None:
        """A host passes 'more' and knows no /more of a chat."""
        from ish.adapters.chat_store import ChatFolder

        store = ChatFolder(tmp_path)
        session = Session()
        session.chat_store = lambda: store
        chats = Chats()
        first, _turn = ask(chats, session, question="why does it reset?")
        chats.close()
        with pytest.raises(ValueError) as raised:
            ask(chats, session, more=True, chat=first)
        assert str(raised.value) == MORE_OF_A_KEPT_CHAT
        assert "/more" not in str(raised.value)
        assert len(session.asked) == 1

"""Test the chat use case: the history, the two searches, and `/more`."""

from pathlib import Path

import pytest

from ish.application.answer import Answer, AnswerPart
from ish.application.chat import (
    CHARS_PER_TOKEN,
    HISTORY_HEADING,
    NOT_COVERED,
    Chat,
    NothingToRead,
    Reading,
    Turn,
    cited,
    history_text,
    merged,
    plan,
    said,
)
from ish.domain.chunk import Chunk
from ish.domain.match import Match


def _chunk(name: str) -> Chunk:
    return Chunk(Path(name), "", "section", "markdown", name, 1, 3)


WATCHDOG = _chunk("watchdog.md")
RESET = _chunk("reset.md")
OTHER = _chunk("other.md")


def _answer(text: str, *cites: Chunk, covered: bool = True) -> Answer:
    parts = (AnswerPart(text, cites),) if covered else ()
    return Answer(parts=parts, covered=covered, sources=cites or (OTHER,))


class Asked:
    """An answer function that records each call and answers in turn."""

    def __init__(self, *answers: Answer) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, Reading, bool]] = []

    def __call__(self, asked: str, reading: Reading, brief: bool) -> Answer:
        self.calls.append((asked, reading, brief))
        return self.answers.pop(0)


class TestATurn:
    def test_the_first_question_reads_no_history(self) -> None:
        asked = Asked(_answer("The watchdog resets the board.", WATCHDOG))
        turn = Chat(asked).ask("  what does the watchdog do  ")
        assert asked.calls == [
            ("what does the watchdog do", Reading(("what does the watchdog do",)), True)
        ]
        assert turn.question == "what does the watchdog do"
        assert turn.brief is True

    def test_a_follow_up_reads_the_history_and_searches_twice(self) -> None:
        asked = Asked(
            _answer("The watchdog resets the board.", WATCHDOG),
            _answer("Its reset value is 0x10.", RESET),
        )
        chat = Chat(asked)
        chat.ask("what does the watchdog do")
        chat.ask("and its reset value?")
        text, reading, _brief = asked.calls[1]
        assert reading == Reading(
            ("and its reset value?", "what does the watchdog do and its reset value?"),
            (WATCHDOG,),
        )
        assert text == (
            f"{HISTORY_HEADING}\n\n"
            "Q: what does the watchdog do\nA: The watchdog resets the board.\n\n"
            "Question: and its reset value?"
        )

    def test_full_mode_asks_for_the_full_answer(self) -> None:
        asked = Asked(_answer("Long.", WATCHDOG))
        Chat(asked, brief=False).ask("why")
        assert asked.calls[0][2] is False

    def test_an_empty_question_is_refused(self) -> None:
        asked = Asked()
        with pytest.raises(ValueError, match="The question is empty."):
            Chat(asked).ask("   ")
        assert asked.calls == []


class TestMore:
    def test_more_reads_what_the_last_answer_read_in_full(self) -> None:
        brief = Answer(
            parts=(AnswerPart("Short.", (WATCHDOG,)),),
            covered=True,
            sources=(WATCHDOG, RESET),
        )
        asked = Asked(brief, _answer("The long answer.", WATCHDOG))
        chat = Chat(asked)
        first = chat.ask("why")
        more = chat.more()
        assert asked.calls[1] == (first.asked, Reading(only=(WATCHDOG, RESET)), False)
        assert (more.question, more.brief) == ("why", False)
        # The full answer stands for the turn in the history.
        assert chat.turns == (more,)

    def test_more_before_an_answer_says_so(self) -> None:
        with pytest.raises(LookupError, match="There is no answer yet"):
            Chat(Asked()).more()

    def test_more_in_a_kept_chat_before_its_own_answer_says_to_ask(self) -> None:
        """A kept answer holds no chunk, so /more cannot write it again."""
        chat = Chat(Asked(), prior="Q: why\nA: It resets.")
        with pytest.raises(LookupError, match="Ask a question to go on"):
            chat.more()


class TestNew:
    def test_new_forgets_the_history(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", RESET))
        chat = Chat(asked)
        chat.ask("first")
        chat.new()
        assert chat.last is None
        chat.ask("second")
        assert asked.calls[1][0] == "second"
        assert asked.calls[1][1] == Reading(("second",))


def _turn(question: str, text: str, covered: bool = True) -> Turn:
    return Turn(question, _answer(text, WATCHDOG, covered=covered), question, True)


class TestHistory:
    def test_an_answer_the_sources_did_not_cover_says_so(self) -> None:
        assert said(_answer("", covered=False)) == NOT_COVERED
        assert history_text([_turn("why", "", covered=False)], 1000) == (
            f"Q: why\nA: {NOT_COVERED}"
        )

    def test_said_keeps_the_cited_parts_with_no_space_before_a_stop(self) -> None:
        answer = Answer(
            parts=(
                AnswerPart(" One ", (WATCHDOG,)),
                AnswerPart(". ", (WATCHDOG,)),
                AnswerPart("  ", (RESET,)),
                AnswerPart("Two", (RESET,)),
            ),
            covered=True,
            sources=(),
        )
        assert said(answer) == "One. Two"

    def test_the_recent_turns_stay_whole_and_older_keep_their_questions(self) -> None:
        turns = [_turn(f"q{n}", "x" * 40) for n in range(1, 6)]
        # Each whole turn is about 50 characters. Two fit, then questions.
        text = history_text(turns, 120)
        assert text == (
            "Earlier questions: q1 | q2 | q3\n\n"
            f"Q: q4\nA: {'x' * 40}\n\n"
            f"Q: q5\nA: {'x' * 40}"
        )

    def test_the_newest_turn_stays_whole_beyond_the_budget(self) -> None:
        text = history_text([_turn("q1", "a"), _turn("q2", "y" * 500)], 100)
        assert text == f"Q: q2\nA: {'y' * 500}"

    def test_the_oldest_questions_go_first(self) -> None:
        turns = [_turn("an old question", "x"), _turn("q2", "x" * 40), _turn("q3", "a")]
        assert history_text(turns, 60).startswith("Q: q2")

    def test_no_turn_is_no_history(self) -> None:
        assert history_text([], 100) == ""

    def test_the_chat_counts_its_budget_in_tokens(self) -> None:
        # A whole turn is about 110 characters, and 248 fit: two turns
        # whole, and the question of the oldest.
        asked = Asked(*[_answer("x" * 100, WATCHDOG) for _ in range(4)])
        chat = Chat(asked, budget_tokens=250 // CHARS_PER_TOKEN)
        for n in range(4):
            chat.ask(f"q{n}")
        assert "Earlier questions: q0" in asked.calls[3][0]


class TestSearch:
    def test_cited_keeps_each_chunk_once_in_order(self) -> None:
        answer = Answer(
            parts=(AnswerPart("a", (RESET, WATCHDOG)), AnswerPart("b", (RESET,))),
            covered=True,
            sources=(),
        )
        assert cited(answer) == (RESET, WATCHDOG)

    def test_merged_keeps_the_best_score_and_adds_the_carry(self) -> None:
        found = merged(
            [[Match(WATCHDOG, 0.5), Match(RESET, 0.3)], [Match(RESET, 0.9)]],
            [WATCHDOG, OTHER],
            limit=5,
        )
        assert found == [Match(RESET, 0.9), Match(WATCHDOG, 0.5), Match(OTHER, 0.0)]

    def test_merged_keeps_the_best_within_the_limit(self) -> None:
        found = merged([[Match(WATCHDOG, 0.5), Match(RESET, 0.3)]], [], limit=1)
        assert found == [Match(WATCHDOG, 0.5)]


class TestPlan:
    def _search(self, ran: list[str]):
        def search(text: str) -> list[Match]:
            ran.append(text)
            return [Match(WATCHDOG, 0.5)] if text == "a" else [Match(RESET, 0.7)]

        return search

    def test_the_first_search_runs_the_queries_and_later_ones_as_asked(self) -> None:
        ran: list[str] = []
        reranker = object()
        found, kept, turns = plan(
            Reading(("a", "b"), (OTHER,)), self._search(ran), 10, reranker, 2
        )
        assert (kept, turns) == (reranker, 2)
        assert found("the question with the history") == [
            Match(RESET, 0.7),
            Match(WATCHDOG, 0.5),
            Match(OTHER, 0.0),
        ]
        assert found("a follow-up") == [Match(RESET, 0.7)]
        assert ran == ["a", "b", "a follow-up"]

    def test_only_reads_those_chunks_with_no_rerank_and_no_follow_up(self) -> None:
        ran: list[str] = []
        found, kept, turns = plan(
            Reading(only=(WATCHDOG, RESET)), self._search(ran), 10, object(), 3
        )
        assert (kept, turns) == (None, 0)
        assert found("anything") == [Match(WATCHDOG, 1.0), Match(RESET, 1.0)]
        assert ran == []


class TestAClaimWithNoSourceStaysOutOfTheHistory:
    """The model reads the history again, so only a cited part may enter it.

    A part with no citation printed in a reply would otherwise come back
    to the model in the next turn as something the chat had said.
    """

    def test_an_uncited_part_is_left_out(self) -> None:
        answer = Answer(
            parts=(
                AnswerPart("The board resets after 5 seconds"),
                AnswerPart("The watchdog resets the board.", (WATCHDOG,)),
            ),
            covered=True,
            sources=(WATCHDOG,),
        )
        assert said(answer) == "The watchdog resets the board."

    def test_an_answer_that_cites_nothing_says_so(self) -> None:
        from ish.application.chat import NO_CLAIM

        answer = Answer(parts=(AnswerPart("Made up."),), covered=True, sources=())
        assert said(answer) == NO_CLAIM

    def test_the_next_turn_reads_no_uncited_claim(self) -> None:
        first = Answer(
            parts=(AnswerPart("Five seconds."), AnswerPart("It resets.", (WATCHDOG,))),
            covered=True,
            sources=(WATCHDOG,),
        )
        asked = Asked(first, _answer("Yes.", RESET))
        chat = Chat(asked)
        chat.ask("what does it do")
        chat.ask("how long")
        assert "Five seconds." not in asked.calls[1][0]
        assert "It resets." in asked.calls[1][0]


class TestAFollowUpSearchesForWhatAModelWrote:
    """A follow-up such as "cool, what about ldap?" names little to search for.

    Searched alone and joined to the question before it, nine follow-ups
    of a private tree ranked the expected section at an MRR of 0.226. A
    query a model wrote from the history ranked it at 0.469, in one
    search.
    """

    def test_the_written_query_is_the_one_search(self) -> None:
        asked = Asked(
            _answer("The watchdog resets.", WATCHDOG), _answer("0x10.", RESET)
        )
        written: list[tuple[str, str]] = []

        def write(question: str, history: str) -> str:
            written.append((question, history))
            return "watchdog reset value"

        chat = Chat(asked, write_query=write)
        first = chat.ask("what does the watchdog do")
        second = chat.ask("and its reset value?")
        assert first.searched == ("what does the watchdog do",)
        assert written == [
            (
                "and its reset value?",
                "Q: what does the watchdog do\nA: The watchdog resets.",
            )
        ]
        assert asked.calls[1][1] == Reading(("watchdog reset value",), (WATCHDOG,))
        assert second.searched == ("watchdog reset value",)

    def test_the_query_reads_a_short_history(self) -> None:
        from ish.application.chat import QUERY_HISTORY_TOKENS

        asked = Asked(*[_answer("x" * 3000, WATCHDOG) for _ in range(3)])
        seen: list[str] = []
        chat = Chat(asked, write_query=lambda q, h: seen.append(h) or q)
        for n in range(3):
            chat.ask(f"q{n}")
        assert len(seen[-1]) <= QUERY_HISTORY_TOKENS * CHARS_PER_TOKEN + 3000

    def test_a_model_that_fails_leaves_the_two_searches(self, caplog) -> None:
        from ish.application.ports.language_model import LanguageModelError

        def fail(question: str, history: str) -> str:
            raise LanguageModelError("claude did not answer.")

        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", RESET))
        chat = Chat(asked, write_query=fail)
        chat.ask("first")
        with caplog.at_level("WARNING"):
            turn = chat.ask("second")
        assert turn.searched == ("second", "first second")
        assert "claude did not answer. Searching for the question" in caplog.text

    def test_more_runs_no_search(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG), _answer("Long.", WATCHDOG))
        chat = Chat(asked, write_query=lambda q, h: q)
        chat.ask("why")
        assert chat.more().searched == ()


class TestQueryTokens:
    def test_the_query_reads_the_history_it_is_given(self) -> None:
        asked = Asked(*[_answer("x" * 3000, WATCHDOG) for _ in range(3)])
        seen: list[str] = []
        chat = Chat(
            asked, write_query=lambda q, h: seen.append(h) or q, query_tokens=10
        )
        for n in range(3):
            chat.ask(f"q{n}")
        assert len(seen[-1]) <= 10 * CHARS_PER_TOKEN + 3000


class TestOneConversation:
    """A chat keeps one session of the model until it ends or /new."""

    def test_every_answer_of_a_chat_names_one_conversation(self) -> None:
        asked = Asked(*[_answer("x", WATCHDOG) for _ in range(3)])
        chat = Chat(asked)
        chat.ask("q1")
        chat.ask("q2")
        chat.more()
        readings = [call[1] for call in asked.calls]
        assert len({r.conversation for r in readings}) == 1
        assert readings[0].conversation
        assert readings[0].numbers is readings[1].numbers is readings[2].numbers

    def test_new_starts_another_conversation(self) -> None:
        asked = Asked(*[_answer("x", WATCHDOG) for _ in range(2)])
        chat = Chat(asked)
        chat.ask("q1")
        chat.new()
        chat.ask("q2")
        first, second = (call[1] for call in asked.calls)
        assert first.conversation != second.conversation
        assert first.numbers is not second.numbers


class TestAKeptChat:
    """A chat says each turn as it ends, and goes on with a kept one."""

    def test_each_turn_and_each_more_is_heard_with_the_id(self) -> None:
        heard: list[tuple[str, int]] = []
        chat = Chat(
            Asked(_answer("A.", WATCHDOG), _answer("Longer.", WATCHDOG)),
            on_turn=lambda chat_id, turns: heard.append((chat_id, len(turns))),
        )
        chat.ask("what does the watchdog do")
        chat.more()
        assert heard == [(chat.id, 1), (chat.id, 1)]

    def test_a_kept_chat_keeps_its_id_and_its_history(self) -> None:
        asked = Asked(_answer("It resets.", RESET))
        chat = Chat(
            asked,
            prior="Q: what does the watchdog do\nA: It barks.",
            conversation="abc",
        )
        assert chat.id == "abc"
        chat.ask("and then?")
        sent = asked.calls[0][0]
        assert sent.startswith(HISTORY_HEADING)
        assert "Q: what does the watchdog do\nA: It barks." in sent
        assert sent.endswith("Question: and then?")

    def test_the_history_of_a_kept_chat_keeps_its_end_within_the_budget(self) -> None:
        asked = Asked(_answer("It resets.", RESET))
        prior = "x" * 50 + "END"
        Chat(asked, prior=prior, budget_tokens=10 // CHARS_PER_TOKEN + 1).ask("q")
        sent = asked.calls[0][0]
        assert "END" in sent
        assert "x" * 50 not in sent

    def test_a_full_budget_leaves_out_the_kept_history(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", RESET))
        chat = Chat(asked, prior="EARLIER", budget_tokens=1)
        chat.ask("first question that fills the budget")
        chat.ask("second")
        assert "EARLIER" not in asked.calls[1][0]

    def test_a_new_chat_forgets_the_kept_history(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG))
        chat = Chat(asked, prior="EARLIER", conversation="abc")
        chat.new()
        chat.ask("q")
        assert chat.id != "abc"
        assert asked.calls[0][0] == "q"


class TestReach:
    """A chat asks its reach before each answer, as every front end does."""

    @staticmethod
    def _chat(reach, asked: list[str]) -> Chat:
        def ask(text, reading, short):
            asked.append(text)
            return Answer(parts=(), covered=False, sources=())

        return Chat(ask, reach=reach)

    def test_a_tree_that_reaches_nothing_asks_no_model(self) -> None:
        asked: list[str] = []

        def nothing() -> str | None:
            raise NothingToRead("/tree has no index yet.")

        chat = self._chat(nothing, asked)
        with pytest.raises(NothingToRead, match="no index"):
            chat.ask("why?")
        assert asked == []
        assert chat.turns == ()

    def test_a_partial_answer_carries_the_note(self) -> None:
        asked: list[str] = []
        chat = self._chat(lambda: "only the place", asked)
        assert chat.ask("why?").note == "only the place"
        assert chat.more().note == "only the place"
        assert len(asked) == 2

    def test_a_full_answer_has_no_note(self) -> None:
        chat = self._chat(lambda: None, [])
        assert chat.ask("why?").note is None

    def test_the_reach_is_asked_once_a_turn(self) -> None:
        calls: list[int] = []

        def reach() -> str | None:
            calls.append(1)
            return None

        chat = self._chat(reach, [])
        chat.ask("why?")
        assert len(calls) == 1
        chat.more()
        assert len(calls) == 2

    def test_a_reach_that_changes_after_the_search_keeps_the_note_it_read(
        self,
    ) -> None:
        """A tree with no index answered from the sources beside it.

        An index that ish-serve finishes after the search changes nothing
        about what the turn read, so the turn keeps its note.
        """
        notes = iter(["beside the tree", None])
        chat = self._chat(lambda: next(notes), [])
        assert chat.ask("why?").note == "beside the tree"

    def test_the_note_of_the_answer_wins(self) -> None:
        """A server sends its note with the chunks, and the answer carries it."""

        def ask(text, reading, short):
            return Answer(parts=(), covered=False, sources=(), note="from the server")

        chat = Chat(ask, reach=lambda: None)
        assert chat.ask("why?").note == "from the server"
        assert chat.more().note == "from the server"

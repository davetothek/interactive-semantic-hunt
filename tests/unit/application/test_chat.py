"""Test the chat use case: the history, the two searches, and `/more`."""

from dataclasses import replace
from pathlib import Path

import pytest

from ish.application.answer import Answer, AnswerBlock, AnswerPart, AnswerRow, Reason
from ish.application.chat import (
    CHARS_PER_TOKEN,
    HISTORY_HEADING,
    NO_CLAIM,
    NOT_COVERED,
    Chat,
    Models,
    NothingToRead,
    Reading,
    Turn,
    cited,
    history_text,
    merged,
    plan,
    said,
    title_of,
)
from ish.application.filters import Filters
from ish.application.ports.language_model import LanguageModelError, Title
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.stop import Stopped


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

    @pytest.mark.parametrize("length", [20_000, 31_999, 32_000])
    def test_two_long_questions_join_within_the_bound_of_a_server(
        self, length: int
    ) -> None:
        """A person pastes a log in each question, and each one is within the bound."""
        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", RESET))
        chat = Chat(asked)
        chat.ask("a" * 32_000)
        later = "b" * length
        turn = chat.ask(later)
        alone, joined = turn.searched
        assert alone == later
        assert joined.endswith(later)
        assert joined.count("a") == max(32_000 - length - 1, 0)
        assert len(joined) <= 32_000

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

    def test_merged_keeps_the_order_of_a_search(self) -> None:
        """A search puts code above a test that has the higher score."""
        found = merged([[Match(WATCHDOG, 0.70), Match(RESET, 0.74)]], [], limit=1)
        assert found == [Match(WATCHDOG, 0.70)]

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

        An index that ish-daemon finishes after the search changes nothing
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


class TestRetry:
    """/retry asks the last question again and takes the place of its turn."""

    def test_retry_searches_again_and_replaces_the_last_turn(self) -> None:
        heard: list[int] = []
        asked = Asked(
            _answer("A.", WATCHDOG), _answer("B.", RESET), _answer("C.", OTHER)
        )
        chat = Chat(asked, on_turn=lambda _chat_id, turns: heard.append(len(turns)))
        chat.ask("what does the watchdog do")
        chat.ask("and its reset?")
        turn = chat.retry()
        assert [t.question for t in chat.turns] == [
            "what does the watchdog do",
            "and its reset?",
        ]
        assert chat.last is turn
        assert said(turn.answer) == "C."
        text, reading, _brief = asked.calls[2]
        # The history holds the turn before, and not the answer it replaces.
        assert "A." in text
        assert "B." not in text
        assert reading.queries == asked.calls[1][1].queries
        assert heard == [1, 2, 2]

    def test_retry_starts_a_new_session_of_the_model(self) -> None:
        """A model that resumes a session must not read the answer it replaces."""
        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", WATCHDOG))
        chat = Chat(asked)
        chat.ask("why")
        chat.retry()
        first, second = (call[1].conversation for call in asked.calls)
        assert first == chat.id
        assert second != first

    def test_retry_before_an_answer_says_so(self) -> None:
        with pytest.raises(LookupError, match="There is no answer yet"):
            Chat(Asked()).retry()

    def test_retry_in_a_kept_chat_before_its_own_answer_says_to_ask(self) -> None:
        chat = Chat(Asked(), prior="Q: why\nA: It resets.")
        with pytest.raises(LookupError, match="/retry needs an answer of this chat"):
            chat.retry()


class TestAChatOpenedAgain:
    """/retry and /edit of a chat that goes on with a kept chat, before it answers.

    The Stop of the Chat view of VS Code starts the server again, which
    opens the chat from the store, and /retry said to ask a question first.
    """

    def _opened(self, *answers: Answer) -> tuple[Chat, Asked]:
        asked = Asked(*answers)
        chat = Chat(asked, prior="Q: why\nA: It resets.", prior_question="why")
        return chat, asked

    def test_retry_asks_the_last_kept_question_as_a_new_turn(self) -> None:
        chat, asked = self._opened(_answer("B.", RESET))
        assert chat.asks_again is True
        turn = chat.retry()
        assert turn.question == "why"
        assert chat.turns == (turn,)
        # The kept turns are history, and the model reads them.
        assert "Q: why\nA: It resets." in asked.calls[0][0]

    def test_edit_asks_the_changed_question_as_a_new_turn(self) -> None:
        chat, _asked = self._opened(_answer("B.", RESET))
        assert chat.last_question() == "why"
        assert chat.edit("why again").question == "why again"
        assert len(chat.turns) == 1

    def test_once_the_chat_answers_retry_replaces_its_own_turn(self) -> None:
        chat, _asked = self._opened(_answer("B.", RESET), _answer("C.", OTHER))
        chat.retry()
        assert chat.asks_again is False
        assert chat.retry().question == "why"
        assert len(chat.turns) == 1

    def test_more_still_says_to_ask(self) -> None:
        chat, _asked = self._opened()
        with pytest.raises(LookupError, match="/more needs an answer of this chat"):
            chat.more()

    def test_a_new_chat_forgets_the_kept_question(self) -> None:
        chat, _asked = self._opened()
        chat.new()
        assert chat.asks_again is False
        with pytest.raises(LookupError, match="There is no answer yet"):
            chat.retry()

    def test_a_question_with_no_history_is_no_kept_question(self) -> None:
        chat = Chat(Asked(), prior_question="why")
        assert chat.asks_again is False

    def test_a_retry_that_fails_keeps_the_last_turn(self) -> None:
        answers = iter([_answer("A.", WATCHDOG)])

        def ask(_text, _reading, _short):
            answer = next(answers, None)
            if answer is None:
                raise LanguageModelError("The model did not reply.")
            return answer

        chat = Chat(ask)
        first = chat.ask("why")
        with pytest.raises(LanguageModelError):
            chat.retry()
        assert chat.turns == (first,)

    def test_a_failed_retry_keeps_the_session_of_the_model(self) -> None:
        """A failed retry left the chat on a new session that held no turn."""
        sessions: list[str] = []
        fail = [False]

        def ask(_text, reading, _short):
            sessions.append(reading.conversation)
            if fail[0]:
                raise LanguageModelError("The model did not reply.")
            return _answer("A.", WATCHDOG)

        chat = Chat(ask)
        chat.ask("why")
        fail[0] = True
        with pytest.raises(LanguageModelError):
            chat.retry()
        with pytest.raises(LanguageModelError):
            chat.edit("why not")
        fail[0] = False
        chat.ask("and?")
        first, retried, edited, after = sessions
        assert after == first
        assert first not in (retried, edited)

    def test_an_interrupt_while_the_store_writes_keeps_one_turn(self) -> None:
        """Ctrl-C while the store kept a retry put the old turn back beside the new."""
        heard: list[int] = []

        def on_turn(_chat_id, turns) -> None:
            heard.append(len(turns))
            if len(heard) == 2:
                raise KeyboardInterrupt

        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", WATCHDOG))
        chat = Chat(asked, on_turn=on_turn)
        chat.ask("why")
        with pytest.raises(KeyboardInterrupt):
            chat.retry()
        assert [said(turn.answer) for turn in chat.turns] == ["B."]


class TestRetryAfterAFailedAnswer:
    """/retry after a failed answer asked the question before it again."""

    @staticmethod
    def _chat() -> tuple[Chat, list[str], list[bool]]:
        asked: list[str] = []
        fail = [False]

        def ask(text, _reading, _short):
            asked.append(text)
            if fail[0]:
                raise LanguageModelError("The model did not reply.")
            return _answer(f"Answer {len(asked)}.", WATCHDOG)

        return Chat(ask), asked, fail

    def test_retry_asks_the_failed_question_as_a_new_turn(self) -> None:
        chat, asked, fail = self._chat()
        chat.ask("first question")
        fail[0] = True
        with pytest.raises(LanguageModelError):
            chat.ask("second question")
        assert chat.failed == "second question"
        fail[0] = False
        turn = chat.retry()
        assert [t.question for t in chat.turns] == ["first question", "second question"]
        assert turn.question == "second question"
        # The new turn reads the first one as history.
        assert "Q: first question" in asked[-1]
        assert chat.failed is None

    def test_edit_changes_the_failed_question_and_asks_it_as_a_new_turn(
        self,
    ) -> None:
        chat, _asked, fail = self._chat()
        chat.ask("first question")
        fail[0] = True
        with pytest.raises(LanguageModelError):
            chat.ask("secnd question")
        assert chat.last_question() == "secnd question"
        fail[0] = False
        chat.edit("second question")
        assert [t.question for t in chat.turns] == ["first question", "second question"]

    def test_a_failed_first_question_is_asked_again(self) -> None:
        chat, _asked, fail = self._chat()
        fail[0] = True
        with pytest.raises(LanguageModelError):
            chat.ask("why")
        fail[0] = False
        assert chat.retry().question == "why"

    def test_after_an_answer_retry_replaces_the_last_turn_again(self) -> None:
        chat, _asked, fail = self._chat()
        fail[0] = True
        with pytest.raises(LanguageModelError):
            chat.ask("why")
        fail[0] = False
        chat.ask("how")
        chat.retry()
        assert [t.question for t in chat.turns] == ["how"]

    def test_new_forgets_the_failed_question(self) -> None:
        chat, _asked, fail = self._chat()
        fail[0] = True
        with pytest.raises(LanguageModelError):
            chat.ask("why")
        chat.new()
        assert chat.failed is None
        with pytest.raises(LookupError, match="There is no answer yet"):
            chat.retry()


class TestRetryAfterAFailedEdit:
    """/retry after a failed edit asked the question before the edit, and lost it."""

    @staticmethod
    def _chat() -> tuple[Chat, list[Exception]]:
        """Return a chat with one answer, and the failures of the next answers."""
        failures: list[Exception] = []

        def ask(text, _reading, _short):
            if failures:
                raise failures.pop(0)
            return _answer(f"To {text.rpartition('Question: ')[2]}.", WATCHDOG)

        chat = Chat(ask)
        chat.ask("first question")
        failures.append(LanguageModelError("The model did not reply."))
        with pytest.raises(LanguageModelError):
            chat.edit("edited question")
        return chat, failures

    def test_retry_asks_the_edited_question_in_place_of_the_last_turn(self) -> None:
        chat, _failures = self._chat()
        assert [t.question for t in chat.turns] == ["first question"]
        assert chat.asks_again is False
        assert chat.last_question() == "edited question"
        chat.retry()
        assert [t.question for t in chat.turns] == ["edited question"]
        assert chat.retry().question == "edited question"

    def test_a_retry_that_fails_too_keeps_it(self) -> None:
        chat, failures = self._chat()
        failures.append(LanguageModelError("The model did not reply."))
        with pytest.raises(LanguageModelError):
            chat.retry()
        assert chat.retry().question == "edited question"

    def test_a_new_question_takes_its_place(self) -> None:
        chat, failures = self._chat()
        chat.ask("next question")
        assert chat.last_question() == "next question"
        chat, failures = self._chat()
        failures.append(LanguageModelError("The model did not reply."))
        with pytest.raises(LanguageModelError):
            chat.ask("next question")
        chat.retry()
        assert [t.question for t in chat.turns] == ["first question", "next question"]
        assert chat.last_question() == "next question"

    def test_a_stopped_question_takes_its_place(self) -> None:
        chat, _failures = self._chat()
        chat.remember("stopped question")
        chat.retry()
        assert chat.last_question() == "stopped question"

    def test_a_full_answer_of_the_last_turn_takes_its_place(self) -> None:
        chat, _failures = self._chat()
        chat.more()
        assert chat.last_question() == "first question"

    def test_a_new_chat_forgets_it(self) -> None:
        chat, _failures = self._chat()
        chat.new()
        with pytest.raises(LookupError, match="There is no answer yet"):
            chat.last_question()

    def test_a_stop_of_its_retry_keeps_it_and_of_another_edit_does_not(self) -> None:
        chat, failures = self._chat()
        failures.append(Stopped())
        with pytest.raises(Stopped):
            chat.retry()
        assert chat.last_question() == "edited question"
        failures.append(Stopped())
        with pytest.raises(Stopped):
            chat.edit("another edit")
        assert chat.last_question() == "first question"


class TestEdit:
    """/edit answers a changed question in place of the last turn."""

    def test_edit_answers_the_new_question_in_place_of_the_last(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", RESET))
        chat = Chat(asked)
        chat.ask("what does the watchdog doo")
        assert chat.last_question() == "what does the watchdog doo"
        turn = chat.edit("  what does the watchdog do ")
        assert chat.turns == (turn,)
        assert turn.question == "what does the watchdog do"
        # The first turn is gone, so the question reads no history.
        assert asked.calls[1][0] == "what does the watchdog do"
        assert asked.calls[1][1] == Reading(("what does the watchdog do",))

    def test_an_empty_edit_is_refused_and_the_turn_stays(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG))
        chat = Chat(asked)
        first = chat.ask("why")
        with pytest.raises(ValueError, match="The question is empty."):
            chat.edit("  ")
        assert chat.turns == (first,)
        assert len(asked.calls) == 1

    def test_edit_before_an_answer_says_so(self) -> None:
        with pytest.raises(LookupError, match="There is no answer yet"):
            Chat(Asked()).last_question()
        with pytest.raises(LookupError, match="There is no answer yet"):
            Chat(Asked()).edit("why")

    def test_edit_in_a_kept_chat_before_its_own_answer_says_to_ask(self) -> None:
        chat = Chat(Asked(), prior="Q: why\nA: It resets.")
        with pytest.raises(LookupError, match="/edit needs an answer of this chat"):
            chat.last_question()


class TestNarrow:
    """/type, /label, and /under narrow the next searches, and alone clear."""

    def test_a_type_narrows_each_search_of_the_next_questions(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", WATCHDOG))
        chat = Chat(asked)
        assert chat.narrow("type", "code test") == Filters(type=("code", "test"))
        chat.ask("why")
        assert asked.calls[0][1].filters == Filters(type=("code", "test"))
        assert chat.narrow("type") == Filters()
        chat.ask("and?")
        assert asked.calls[1][1].filters == Filters()

    def test_each_filter_word_reads_as_a_query_writes_it(self) -> None:
        chat = Chat(Asked())
        chat.narrow("type", "doc,test")
        chat.narrow("label", "hwe,sys specs")
        filters = chat.narrow("under", "src/")
        assert filters == Filters(
            under="src/", type=("doc", "test"), label=("hwe,sys", "specs")
        )
        assert filters.words() == "type:doc,test label:hwe,sys label:specs under:src/"
        assert chat.narrow("label", "") == Filters(under="src/", type=("doc", "test"))

    def test_a_label_is_left_out_of_each_search(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG))
        chat = Chat(asked)
        chat.narrow("label", "board -old,-draft")
        chat.ask("why")
        filters = asked.calls[0][1].filters
        assert filters == Filters(label=("board", "-old,-draft"))
        assert filters.words() == "label:board label:-old,-draft"

    @pytest.mark.parametrize(
        ("value", "refused", "alone"),
        [
            ("-label:old", "-label:old", "-old"),
            ("board,-type:doc", "-type:doc", "-doc"),
            ("-lang:", "-lang:", "-NAME"),
        ],
    )
    def test_a_filter_word_behind_the_sign_is_refused(
        self, value: str, refused: str, alone: str
    ) -> None:
        """No label has that name, so the chat showed a filter that did nothing."""
        chat = Chat(Asked())
        with pytest.raises(ValueError) as raised:
            chat.narrow("label", value)
        assert str(raised.value) == (
            f"{refused} names a filter. Give the label alone, as in /label {alone}."
        )
        assert chat.filters == Filters()

    def test_a_sign_with_no_label_narrows_nothing(self) -> None:
        assert Chat(Asked()).narrow("label", "-") == Filters()

    def test_a_value_the_filter_cannot_take_is_refused(self) -> None:
        chat = Chat(Asked())
        chat.narrow("type", "doc")
        with pytest.raises(ValueError, match="lang is no filter of a chat"):
            chat.narrow("lang", "cpp")
        with pytest.raises(ValueError, match="Give one path"):
            chat.narrow("under", "src docs")
        with pytest.raises(ValueError, match="takes a directory path"):
            chat.narrow("under", "src/*")
        assert chat.filters == Filters(type=("doc",))

    def test_under_takes_several_directories_joined_by_commas(self) -> None:
        chat = Chat(Asked())
        assert chat.narrow("under", "src/ish/,docs/") == Filters(under="src/ish/,docs/")

    @pytest.mark.parametrize(
        ("word", "value", "refused"),
        [
            (
                "type",
                "lang:cpp",
                "lang:cpp names a filter. Give the type alone, as in /type cpp.",
            ),
            (
                "type",
                "doc,type:code",
                "type:code names a filter. Give the type alone, as in /type code.",
            ),
            (
                "label",
                "hwe label:",
                "label: names a filter. Give the label alone, as in /label NAME.",
            ),
            (
                "under",
                "under:src/",
                "under:src/ names a filter. Give the under alone, as in /under src/.",
            ),
        ],
    )
    def test_a_value_that_names_a_filter_is_refused(
        self, word: str, value: str, refused: str
    ) -> None:
        chat = Chat(Asked())
        with pytest.raises(ValueError) as caught:
            chat.narrow(word, value)
        assert str(caught.value) == refused
        assert chat.filters == Filters()

    def test_a_colon_that_names_no_filter_is_a_value(self) -> None:
        assert Chat(Asked()).narrow("under", "C:/src") == Filters(under="C:/src")

    def test_new_keeps_the_filters_and_the_model(self) -> None:
        chat = Chat(Asked(), models=lambda: ("sonnet", "haiku"))
        chat.narrow("type", "doc")
        chat.use_model("haiku")
        chat.new()
        assert chat.filters == Filters(type=("doc",))
        assert chat.model == "haiku"

    def test_the_filters_of_the_chat_win_over_the_given_ones(self) -> None:
        reading = Reading(filters=Filters(under="src/", type=("doc",)))
        given = {"lang": ("cpp",), "type": ("code",), "label": ("hwe",)}
        assert reading.narrowed(given) == {
            "lang": ("cpp",),
            "type": ("doc",),
            "label": ("hwe",),
            "under": "src/",
        }


class TestModel:
    """/model answers the next questions with another model of the backend."""

    @staticmethod
    def _chat(asked: Asked) -> Chat:
        return Chat(asked, models=lambda: ("sonnet", "haiku"))

    def test_the_model_in_use_is_the_one_of_the_settings_at_first(self) -> None:
        models = self._chat(Asked()).models()
        assert models == Models("sonnet", ("sonnet", "haiku"))
        assert str(models) == "Model: sonnet. Choices: sonnet, haiku."

    def test_a_chosen_model_answers_the_next_questions_and_more(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", WATCHDOG))
        chat = self._chat(asked)
        assert chat.use_model("haiku") == Models("haiku", ("sonnet", "haiku"))
        chat.ask("why")
        chat.more()
        assert [call[1].model for call in asked.calls] == ["haiku", "haiku"]
        assert chat.models().in_use == "haiku"

    def test_the_model_of_the_settings_is_named_by_no_model(self) -> None:
        chat = self._chat(Asked())
        chat.use_model("haiku")
        chat.use_model("sonnet")
        assert chat.model == ""

    def test_a_name_that_is_no_choice_is_refused_in_one_line(self) -> None:
        chat = self._chat(Asked())
        with pytest.raises(ValueError) as caught:
            chat.use_model("opus")
        assert str(caught.value) == (
            "opus is no model of this chat. Choose one of: sonnet, haiku."
        )
        assert chat.model == ""

    def test_a_chat_with_no_models_offers_none(self) -> None:
        chat = Chat(Asked())
        assert str(chat.models()) == "No model to choose from."
        with pytest.raises(ValueError, match="Choose one of: none"):
            chat.use_model("haiku")


class TestPins:
    """/pin makes each next answer read a source, whatever the search finds."""

    def test_a_pin_reaches_each_next_reading_and_unpin_clears_it(self) -> None:
        asked = Asked(*(_answer("It resets.", WATCHDOG) for _ in range(3)))
        chat = Chat(asked)
        chat.ask("what does the watchdog do")
        assert chat.pin(WATCHDOG) == (WATCHDOG,)
        assert chat.pin(WATCHDOG) == (WATCHDOG,)
        chat.ask("and its reset value?")
        assert asked.calls[1][1].pinned == (WATCHDOG,)
        chat.unpin()
        chat.ask("and the timeout?")
        assert asked.calls[2][1].pinned == ()

    def test_a_new_chat_keeps_its_pins_as_it_keeps_its_filters(self) -> None:
        chat = Chat(Asked(), pins=(RESET, RESET))
        chat.new()
        assert chat.pins == (RESET,)

    def test_more_reads_what_the_last_answer_read_and_no_pin(self) -> None:
        asked = Asked(_answer("It resets.", WATCHDOG), _answer("It resets.", WATCHDOG))
        chat = Chat(asked, pins=(RESET,))
        chat.ask("what does the watchdog do")
        chat.more()
        assert asked.calls[1][1].pinned == ()


class TestWhy:
    """/why gives the reasons of the last answer, and /more keeps them."""

    def test_why_needs_an_answer(self) -> None:
        with pytest.raises(LookupError, match="no answer yet"):
            Chat(Asked()).why()

    def test_why_gives_the_reasons_of_the_last_answer(self) -> None:
        reason = Reason(WATCHDOG, 0.8, "doc", "haiku")
        answer = replace(_answer("It resets.", WATCHDOG), reasons=(reason,))
        chat = Chat(Asked(answer))
        chat.ask("what does the watchdog do")
        assert chat.why() == (reason,)

    def test_more_keeps_the_reasons_of_the_answer_that_chose(self) -> None:
        reason = Reason(WATCHDOG, 0.8, "doc", "haiku")
        first = replace(_answer("It resets.", WATCHDOG), reasons=(reason,))
        full = Answer(
            parts=(AnswerPart("It resets.", (WATCHDOG,)),),
            covered=True,
            sources=(WATCHDOG, RESET),
        )
        chat = Chat(Asked(first, full))
        chat.ask("what does the watchdog do")
        chat.more()
        assert chat.why() == (reason, Reason(RESET, None, "read before"))

    def test_more_names_a_chunk_the_model_looked_up_as_looked_up(self) -> None:
        """/more called a chunk the model read by its path a chunk read before."""
        reason = Reason(WATCHDOG, 0.8, "doc", "haiku")
        first = replace(_answer("It resets.", WATCHDOG), reasons=(reason,))
        looked = Reason(RESET, None, "looked up")
        full = Answer(
            parts=(AnswerPart("It resets.", (WATCHDOG,)),),
            covered=True,
            sources=(WATCHDOG, RESET),
            reasons=(Reason(WATCHDOG, None, "read before"), looked),
        )
        chat = Chat(Asked(first, full))
        chat.ask("what does the watchdog do")
        chat.more()
        assert chat.why() == (reason, looked)


class TestThePinsOfAChat:
    def test_a_chat_pins_at_most_three_sources(self) -> None:
        chat = Chat(Asked(), pins=(WATCHDOG, RESET, OTHER))
        with pytest.raises(ValueError, match="at most 3 sources"):
            chat.pin(_chunk("fourth.md"))
        assert chat.pin(RESET) == (WATCHDOG, RESET, OTHER)

    def test_a_pin_the_answer_did_not_read_is_named_on_the_turn(self) -> None:
        chat = Chat(Asked(_answer("It resets.", WATCHDOG)), pins=(RESET, WATCHDOG))
        turn = chat.ask("what does the watchdog do")
        assert turn.unread == (RESET,)


class Titler:
    """A rerank model that writes the title it is given, or fails."""

    model_name = "haiku"

    def __init__(self, text: str = "", fails: bool = False) -> None:
        self.text = text
        self.fails = fails
        self.calls: list[str] = []

    def title(self, turn: str) -> Title:
        self.calls.append(turn)
        if self.fails:
            raise LanguageModelError("The model is gone.")
        return Title(self.text, input_tokens=40)


class TestTitleOf:
    """The rerank model names a chat in one cheap call, else the chat has none."""

    def _turn(self) -> Turn:
        return Turn(
            "what does the watchdog do", _answer("It resets.", WATCHDOG), "", True
        )

    def test_no_rerank_model_writes_no_title(self) -> None:
        assert title_of(None, self._turn()) == ""

    def test_the_model_reads_the_first_turn_through_its_title_call(self) -> None:
        model = Titler("Watchdog reset")
        assert title_of(model, self._turn()) == "Watchdog reset"
        assert model.calls == ["Q: what does the watchdog do\nA: It resets."]

    def test_a_model_that_fails_writes_no_title(self) -> None:
        assert title_of(Titler(fails=True), self._turn()) == ""


OVERVIEW = "What does this tree do?"
TABLE = AnswerBlock(
    "table",
    columns=("Part", "Chunks"),
    rows=(AnswerRow(("`docs`", "80")),),
    own=True,
)


class TestAQuestionAboutTheWholeTree:
    """The history above a question hid that it asks about the tree itself."""

    def test_the_reading_holds_the_words_that_a_person_typed(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", RESET))
        chat = Chat(asked)
        chat.ask("why")
        chat.ask(f"  {OVERVIEW} ")
        text, reading, _brief = asked.calls[1]
        assert text.startswith(HISTORY_HEADING)
        assert reading.question == OVERVIEW

    def test_no_model_writes_a_query_for_it(self) -> None:
        """The question names its subject, and an overview runs no such query."""

        def write(question: str, history: str) -> str:
            raise AssertionError("a model wrote a query")

        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", RESET))
        chat = Chat(asked, write_query=write)
        chat.ask("why")
        assert chat.ask(OVERVIEW).searched == (OVERVIEW,)

    def test_more_carries_the_table_of_the_last_answer(self) -> None:
        pages = ((WATCHDOG, "`docs`"),)
        brief = replace(_answer("Short.", WATCHDOG), blocks=(TABLE,), pages=pages)
        asked = Asked(brief, _answer("Long.", WATCHDOG))
        chat = Chat(asked)
        chat.ask(OVERVIEW)
        chat.more()
        reading = asked.calls[1][1]
        assert (reading.only, reading.table) == ((WATCHDOG,), TABLE)
        assert reading.pages == pages

    def test_the_history_names_the_parts_and_then_the_cited_claims(self) -> None:
        """The next question read "The answer cited no source" of the overview."""
        held = "The index holds `docs` (chunks: 80)."
        answer = replace(_answer("It holds pages.", WATCHDOG), blocks=(TABLE,))
        assert said(answer) == f"{held} It holds pages."
        assert said(replace(answer, parts=())) == held

    def test_the_next_question_and_its_query_read_the_parts(self) -> None:
        histories: list[str] = []

        def write(question: str, history: str) -> str:
            histories.append(history)
            return "query"

        overview = replace(_answer("x"), parts=(), blocks=(TABLE,), sources=())
        asked = Asked(overview, _answer("B.", RESET))
        chat = Chat(asked, write_query=write)
        chat.ask(OVERVIEW)
        chat.ask("what is in docs")
        for text in (*histories, asked.calls[1][0]):
            assert "A: The index holds `docs` (chunks: 80)." in text
            assert NO_CLAIM not in text

    def test_the_title_reads_the_parts(self) -> None:
        overview = replace(_answer("x"), parts=(), blocks=(TABLE,))
        model = Titler("The tree")
        assert title_of(model, Turn(OVERVIEW, overview, "", True)) == "The tree"
        assert model.calls == [
            f"Q: {OVERVIEW}\nA: The index holds `docs` (chunks: 80)."
        ]

    @pytest.mark.parametrize("prior", ["", "Q: hello\nA: hi"])
    def test_the_reading_says_when_the_chat_has_an_earlier_turn(
        self, prior: str
    ) -> None:
        asked = Asked(*[_answer("A.", WATCHDOG)] * 4)
        chat = Chat(asked, prior=prior, conversation="kept")
        chat.ask("why")
        chat.retry()
        chat.ask("and then")
        chat.retry()
        first = bool(prior)
        assert [reading.later for _text, reading, _brief in asked.calls] == [
            first,
            first,
            True,
            True,
        ]

    def test_a_later_question_about_a_server_gets_a_query(self) -> None:
        asked = Asked(_answer("A.", WATCHDOG), _answer("B.", RESET))
        chat = Chat(asked, write_query=lambda question, history: "the ish server")
        chat.ask("how does the server start")
        assert chat.ask("What does this server do?").searched == ("the ish server",)

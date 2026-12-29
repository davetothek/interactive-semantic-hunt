"""Test that the stop of a person reaches each call of a turn, and ends the turn."""

import threading
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from ish.application.answer import Answer, AnswerPart, AnswerQuestion
from ish.application.asking import Fetched, ask
from ish.application.chat import Chat, Reading, Turn
from ish.application.glossary import Glossary
from ish.application.grounding import review
from ish.application.ports.language_model import (
    Block,
    Claim,
    LanguageModelError,
    Passage,
    Quote,
    Reply,
    Selection,
    Source,
    Verdicts,
)
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.stop import Stop, Stopped

PATIENCE = 60.0
CHUNK = Chunk(Path("watchdog.md"), "", "section", "markdown", "Watchdog", 1, 3)
TEXT = "The watchdog resets the board."


def _answer(text: str) -> Answer:
    return Answer(parts=(AnswerPart(text, (CHUNK,)),), covered=True, sources=(CHUNK,))


class Model:
    """A model that works in *slow* until a stop ends its request."""

    model_name = "fake"

    def __init__(self, slow: str = "") -> None:
        self.slow = slow
        self.works = threading.Event()
        self.calls: list[str] = []

    def _call(self, kind: str, stop: Stop | None) -> None:
        self.calls.append(kind)
        assert stop is not None, f"{kind} got no stop"
        ended = threading.Event()
        with stop.ends(ended.set):
            if kind == self.slow:
                self.works.set()
                assert ended.wait(PATIENCE)

    def _reply(self) -> Reply:
        passage = Passage(TEXT, ("1",), (Quote("1", TEXT),))
        return Reply((passage,), True, blocks=(Block("prose", passages=(passage,)),))

    def answer(self, question, sources, on_block=None, conversation="", stop=None):
        self._call("answer", stop)
        return self._reply()

    def step(
        self,
        question,
        sources,
        searched,
        turns_left,
        on_block=None,
        notes=(),
        conversation="",
        stop=None,
    ):
        self._call("step", stop)
        return self._reply()

    def check(self, claims: Sequence[Claim], stop: Stop | None = None) -> Verdicts:
        self._call("check", stop)
        return Verdicts(("stated",) * len(claims))

    def select(
        self, question, candidates: Sequence[Source], limit, stop=None
    ) -> Selection:
        self._call("select", stop)
        return Selection(("1",))


def _ask(model: Model, stop: Stop, turns: int = 0) -> Answer:
    return ask(
        "q",
        fetch=lambda text, kinds, count: Fetched([Match(CHUNK, 1.0)]),
        type=(),
        model=model,
        reranker=model,
        rerank_candidates=10,
        ask_chunks=10,
        hidden=(),
        turns=turns,
        default_turns=0,
        reading=Reading(("q",), stop=stop),
        read=lambda chunk: TEXT,
        glossary=Glossary(),
        kind_of=lambda chunk: "doc",
        judge=model,
    )


def _on_a_thread(call: Callable[[], object]) -> tuple[threading.Thread, list]:
    raised: list[BaseException] = []

    def run() -> None:
        try:
            call()
        except BaseException as exc:
            raised.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, raised


class TestAnAnswer:
    @pytest.mark.parametrize(
        ("slow", "turns", "calls"),
        [
            ("select", 0, ["select"]),
            ("answer", 0, ["select", "answer"]),
            ("step", 1, ["select", "step"]),
            ("check", 0, ["select", "answer", "check"]),
        ],
    )
    def test_a_stop_ends_each_call_and_starts_no_other(
        self, slow: str, turns: int, calls: list[str]
    ) -> None:
        model, stop = Model(slow), Stop()
        thread, raised = _on_a_thread(lambda: _ask(model, stop, turns))
        assert model.works.wait(PATIENCE)
        assert stop.stop()
        thread.join(PATIENCE)
        assert [type(exc) for exc in raised] == [Stopped]
        assert model.calls == calls

    def test_an_answer_that_no_one_stops_is_whole(self) -> None:
        assert _ask(Model(), Stop()).covered

    def test_an_answer_with_no_handle_gives_the_models_none(self) -> None:
        """A backend that a person wrote needs no argument that no one uses."""

        class Old:
            model_name = "old"

            def answer(self, question, sources) -> Reply:
                return Reply((Passage(TEXT, ("1",)),), True)

        answer = AnswerQuestion(
            search=lambda text: [Match(CHUNK, 1.0)],
            model=Old(),  # type: ignore[arg-type]
            read=lambda chunk: TEXT,
        ).answer("q")
        assert answer.covered

    def test_a_check_with_no_handle_gives_the_judge_none(self) -> None:
        class Judge:
            def check(self, claims) -> Verdicts:
                return Verdicts(("stated",) * len(claims))

        reply = Model()._reply()
        assert review(reply, {"1": TEXT}, Judge()).claims == 1  # type: ignore[arg-type]


class Session:
    """The answers of a chat, which a test stops in the middle."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, Reading]] = []
        # Called while the next answer runs.
        self.during: Callable[[], None] | None = None

    def __call__(self, asked: str, reading: Reading, brief: bool) -> Answer:
        self.asked.append((asked, reading))
        during, self.during = self.during, None
        if during is not None:
            during()
        return _answer(f"Answer {len(self.asked)}.")


def _chat(session: Session, **options) -> tuple[Chat, list[tuple[Turn, ...]]]:
    kept: list[tuple[Turn, ...]] = []
    chat = Chat(session, on_turn=lambda _id, turns: kept.append(turns), **options)
    return chat, kept


class TestAChat:
    def test_the_answer_reads_the_handle_of_the_turn(self) -> None:
        session, stop = Session(), Stop()
        chat, _ = _chat(session)
        chat.ask("why", stop=stop)
        assert session.asked[0][1].stop is stop

    @pytest.mark.parametrize(
        "turn",
        [
            lambda chat, stop: chat.ask("next", stop=stop),
            lambda chat, stop: chat.retry(stop=stop),
            lambda chat, stop: chat.edit("other", stop=stop),
            lambda chat, stop: chat.more(stop=stop),
        ],
    )
    def test_a_result_after_the_stop_is_not_kept(self, turn) -> None:
        """The answer of the model can be ready as the person stops it."""
        session, stop = Session(), Stop()
        chat, kept = _chat(session)
        first = chat.ask("why")
        session.during = lambda: stop.stop()
        with pytest.raises(Stopped):
            turn(chat, stop)
        assert chat.turns == (first,)
        assert kept == [(first,)]

    @pytest.mark.parametrize(
        "turn",
        [
            lambda chat, stop: chat.ask("next", stop=stop),
            lambda chat, stop: chat.retry(stop=stop),
            lambda chat, stop: chat.edit("other", stop=stop),
            lambda chat, stop: chat.more(stop=stop),
        ],
    )
    def test_the_next_question_starts_a_session_of_the_model(self, turn) -> None:
        """The session of before can hold the stopped question and its answer."""
        session, stop = Session(), Stop()
        chat, _ = _chat(session)
        chat.ask("first")
        chat.ask("second")
        session.during = lambda: stop.stop()
        with pytest.raises(Stopped):
            turn(chat, stop)
        chat.ask("third")
        chat.ask("fourth")
        first, second, stopped, third, fourth = (
            reading.conversation for _, reading in session.asked
        )
        assert first == second
        assert third == fourth
        assert third not in (first, stopped)
        # The store keeps the chat under the same id.
        assert {reading.chat for _, reading in session.asked} == {chat.id}

    def test_a_kept_answer_cannot_be_stopped(self) -> None:
        stop = Stop()
        chat, kept = _chat(Session())
        turn = chat.ask("why", stop=stop)
        assert not stop.stop()
        assert kept == [(turn,)]

    def test_the_chat_does_not_change_while_an_answer_runs(self) -> None:
        """A window reads the chat right after a stop, before the thread ends."""
        session = Session()
        chat, _ = _chat(session)
        first = chat.ask("why")
        seen: list[object] = []
        session.during = lambda: seen.append((chat.turns, chat.asks_again))
        chat.retry()
        assert seen == [((first,), False)]

    def test_retry_asks_the_stopped_question_as_a_new_turn(self) -> None:
        session, stop = Session(), Stop()
        chat, kept = _chat(session)
        session.during = lambda: stop.stop()
        with pytest.raises(Stopped):
            chat.ask("why", stop=stop)
        chat.remember("why")
        assert chat.asks_again
        assert chat.last_question() == "why"
        turn = chat.retry()
        assert turn.question == "why"
        assert chat.turns == (turn,)
        assert not chat.asks_again

    def test_a_stopped_question_that_ends_late_hides_no_later_one(self) -> None:
        """The thread of the first question ends after the second is stopped."""
        session, stop = Session(), Stop()
        chat, _ = _chat(session)

        def later() -> None:
            stop.stop()
            chat.remember("second")

        session.during = later
        with pytest.raises(Stopped):
            chat.ask("first", stop=stop)
        assert chat.last_question() == "second"

    def test_an_error_after_the_stop_is_a_stop(self) -> None:
        """A search that fails late says nothing to a person who left it."""
        session, stop = Session(), Stop()
        chat, _ = _chat(session)

        def broken() -> None:
            stop.stop()
            raise OSError("the embedder is gone")

        session.during = broken
        with pytest.raises(Stopped):
            chat.ask("why", stop=stop)

    def test_an_error_of_a_full_answer_after_the_stop_is_a_stop(self) -> None:
        """``/more`` reads its sources again, and a read can fail late."""
        session, stop = Session(), Stop()
        chat, _ = _chat(session)
        first = chat.ask("why")

        def broken() -> None:
            stop.stop()
            raise OSError("the file is gone")

        session.during = broken
        with pytest.raises(Stopped):
            chat.more(stop=stop)
        assert chat.turns == (first,)

    def test_a_stop_of_the_query_searches_for_nothing(self) -> None:
        """A model that fails to write the query leaves the search to go on."""
        session, stop = Session(), Stop()

        def write(question: str, history: str, stop: Stop) -> str:
            stop.stop()
            raise LanguageModelError("the connection ended")

        chat, _ = _chat(session, write_query=write)
        chat.ask("why")
        with pytest.raises(Stopped):
            chat.ask("and then", stop=stop)
        assert len(session.asked) == 1

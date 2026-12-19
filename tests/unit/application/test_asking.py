"""Test the one answer path of every session, with the parts of each."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from ish.application import asking
from ish.application.answer import SourceNumbers
from ish.application.candidates import KINDS
from ish.application.chat import Reading
from ish.application.glossary import Glossary
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from tests.unit.application.test_answer import FakeModel, FakeReranker, make_chunk

BOOT = make_chunk("boot")


class ChatModel(FakeModel):
    """Answer as ``FakeModel`` does, in the conversation that ``ask`` names."""

    def answer(self, question: str, sources, **named: object):
        return super().answer(question, sources)


@dataclass
class Parts:
    """The parts one session gives: a fetch, a reader, and its extras."""

    name: str
    fetched: list[tuple[str, tuple[str, ...], int]] = field(default_factory=list)
    prefetched: list[tuple[Chunk, ...]] = field(default_factory=list)

    note: str | None = None
    # The note of each search in turn. A search past the last gives *note*.
    notes: list[str | None] = field(default_factory=list)

    def fetch(self, text: str, kinds: Sequence[str], count: int) -> asking.Fetched:
        self.fetched.append((text, tuple(kinds), count))
        note = self.notes.pop(0) if self.notes else self.note
        return asking.Fetched([Match(BOOT, 0.9)], note)

    def read(self, chunk: Chunk) -> str | None:
        return chunk.text

    def extras(self) -> dict[str, Any]:
        """Return what only the session of a tree on this machine gives."""
        if self.name == "server":
            return {}
        return {
            "prefetch": lambda chunks: self.prefetched.append(tuple(chunks)),
            "lookup": lambda ref: None,
        }


@pytest.fixture(params=["here", "server"])
def parts(request: pytest.FixtureRequest) -> Parts:
    return Parts(request.param)


def answered(parts: Parts, **given: Any):
    keywords: dict[str, Any] = {
        "type": (),
        "model": ChatModel(),
        "reranker": None,
        "rerank_candidates": 50,
        "ask_chunks": 10,
        "hidden": (),
        "turns": None,
        "default_turns": 0,
        "reading": None,
        "glossary": Glossary(),
        "kind_of": lambda chunk: "doc",
    }
    return asking.ask(
        "how does it start",
        fetch=parts.fetch,
        read=parts.read,
        **(keywords | parts.extras() | given),
    )


class TestTheSearchOfAnAnswer:
    def test_with_no_rerank_it_reads_the_best_as_ranked(self, parts: Parts) -> None:
        answer = answered(parts)
        assert answer.covered
        assert parts.fetched == [("how does it start", (), 10)]

    def test_a_rerank_gets_the_best_of_each_type(self, parts: Parts) -> None:
        answered(parts, reranker=FakeReranker(("1",)))
        assert parts.fetched[0] == ("how does it start", (), 50)
        assert [kinds for _, kinds, _ in parts.fetched[1:]] == [(k,) for k in KINDS]

    def test_a_type_of_the_call_is_the_whole_search(self, parts: Parts) -> None:
        answered(parts, type=("code",), reranker=FakeReranker(("1",)))
        assert parts.fetched == [("how does it start", ("code",), 50)]

    def test_a_hidden_type_joins_an_answer_with_no_rerank(self, parts: Parts) -> None:
        answered(parts, hidden=("register",))
        assert [kinds for _, kinds, _ in parts.fetched] == [(), ("register",)]

    def test_a_chat_that_reads_only_its_chunks_searches_nothing(
        self, parts: Parts
    ) -> None:
        answer = answered(parts, reading=Reading(only=(BOOT,)))
        assert parts.fetched == []
        assert list(answer.sources) == [BOOT]

    def test_a_chat_runs_the_queries_of_its_reading(self, parts: Parts) -> None:
        answered(parts, reading=Reading(queries=("boot order", "start")))
        assert [text for text, _, _ in parts.fetched] == ["boot order", "start"]


def test_the_extras_of_a_session_reach_the_answer() -> None:
    parts = Parts("here")
    answered(parts)
    assert [list(c) for c in parts.prefetched] == [[BOOT]]


def test_a_chat_numbers_the_sources_through_its_reading(parts: Parts) -> None:
    numbers = SourceNumbers()
    numbers.of(make_chunk("earlier"))
    model = ChatModel()
    answered(parts, model=model, reading=Reading(queries=("boot",), numbers=numbers))
    [(_, sources)] = model.calls
    assert [source.id for source in sources] == ["2"]


def test_the_lookup_of_the_session_is_the_one_the_answer_uses(monkeypatch) -> None:
    built: list[dict[str, Any]] = []
    real = asking.AnswerQuestion

    def spy(**given: Any):
        built.append(given)
        return real(**given)

    monkeypatch.setattr(asking, "AnswerQuestion", spy)
    parts = Parts("here")
    lookup = parts.extras()["lookup"]
    answered(parts, lookup=lookup)
    assert built[0]["lookup"] is lookup


class TestTheNoteOfAnAnswer:
    """The note of a partial answer travels with the search that sent it."""

    def test_the_note_of_a_search_reaches_the_answer(self, parts: Parts) -> None:
        parts.note = "beside the tree"
        assert answered(parts).note == "beside the tree"

    def test_a_search_with_no_note_gives_a_full_answer(self, parts: Parts) -> None:
        assert answered(parts).note is None

    def test_the_note_of_a_reading_is_kept_when_no_search_sends_one(
        self, parts: Parts
    ) -> None:
        reading = Reading(queries=("boot",), note="beside the tree")
        assert answered(parts, reading=reading).note == "beside the tree"

    @pytest.mark.parametrize(
        "notes", [["beside the tree", None], [None, "beside the tree"]]
    )
    def test_a_search_with_no_note_keeps_the_note_of_another(
        self, parts: Parts, notes: list[str | None]
    ) -> None:
        parts.notes = list(notes)
        reading = Reading(queries=("boot order", "start"))
        assert answered(parts, reading=reading).note == "beside the tree"
        assert len(parts.fetched) == 2

    def test_the_last_note_wins_over_an_earlier_note(self, parts: Parts) -> None:
        parts.notes = ["the first note", "the last note"]
        reading = Reading(queries=("boot order", "start"))
        assert answered(parts, reading=reading).note == "the last note"


DOC = make_chunk("spec")
CODE = make_chunk("handler")
EARLIER = make_chunk("earlier")
PINNED = make_chunk("pinned")


def by_kind(text: str, kinds: Sequence[str], count: int) -> asking.Fetched:
    """Find the spec for prose and the handler for code, as a tree of both."""
    found = {(): [Match(DOC, 0.9), Match(CODE, 0.5)], ("doc",): [Match(DOC, 0.9)]}
    found[("code",)] = [Match(CODE, 0.5)]
    return asking.Fetched(found.get(tuple(kinds), []))


def reasoned(fetch: asking.Fetch = by_kind, **given: Any):
    keywords: dict[str, Any] = {
        "type": (),
        "model": ChatModel(),
        "reranker": None,
        "rerank_candidates": 50,
        "ask_chunks": 10,
        "hidden": (),
        "turns": None,
        "default_turns": 0,
        "reading": None,
        "glossary": Glossary(),
        "kind_of": lambda chunk: "doc",
    }
    return asking.ask(
        "what handles it", fetch=fetch, read=lambda c: c.text, **(keywords | given)
    )


class TestTheReasonsOfAnAnswer:
    """An answer says why it read each source, for /why: score, slot, and rerank."""

    def test_a_rerank_names_the_type_slot_and_the_model(self) -> None:
        answer = reasoned(reranker=FakeReranker(("1", "2")))
        assert [(r.chunk, r.score, r.slot, r.chosen) for r in answer.reasons] == [
            (DOC, 0.9, "doc", "picker"),
            (CODE, 0.5, "code", "picker"),
        ]

    def test_no_rerank_reads_the_best_overall(self) -> None:
        answer = reasoned()
        assert [(r.slot, r.chosen) for r in answer.reasons] == [
            ("overall", ""),
            ("overall", ""),
        ]

    def test_a_hidden_type_names_its_slot(self) -> None:
        def hidden(text: str, kinds: Sequence[str], count: int) -> asking.Fetched:
            return asking.Fetched([Match(CODE, 0.4)] if kinds else [Match(DOC, 0.9)])

        answer = reasoned(hidden, hidden=("register",))
        assert [r.slot for r in answer.reasons] == ["overall", "register"]

    def test_a_chunk_the_last_answer_cited_has_no_score(self) -> None:
        answer = reasoned(reading=Reading(queries=("x",), carry=(EARLIER,)))
        assert [(r.chunk, r.score, r.slot) for r in answer.reasons][-1] == (
            EARLIER,
            None,
            "cited before",
        )

    def test_a_pin_reads_first_with_the_slot_pinned(self) -> None:
        answer = reasoned(
            reranker=FakeReranker(("1",)),
            reading=Reading(queries=("x",), pinned=(PINNED, CODE)),
        )
        assert [(r.chunk, r.score, r.slot, r.chosen) for r in answer.reasons] == [
            (PINNED, None, "pinned", ""),
            (CODE, 0.5, "pinned", ""),
            (DOC, 0.9, "doc", "picker"),
        ]

    def test_the_chunks_of_a_reading_alone_were_read_before(self) -> None:
        answer = reasoned(reading=Reading(only=(DOC,), pinned=(PINNED,)))
        assert [(r.chunk, r.score, r.slot) for r in answer.reasons] == [
            (DOC, None, "read before")
        ]


class TestTheOfferedChunks:
    """A later search is a follow-up, and a chunk no search gave was looked up."""

    @staticmethod
    def _offered(*searches: list[Match]) -> asking._Offered:
        found = iter(searches)
        offered = asking._Offered(lambda text: next(found), {}, None)
        for _search in searches:
            offered.search("q")
        return offered

    def test_a_follow_up_and_a_file_the_model_looked_up(self) -> None:
        from ish.application.answer import Answer

        offered = self._offered([Match(DOC, 0.9)], [Match(CODE, 0.7), Match(DOC, 0.2)])
        answer = Answer(
            parts=(),
            covered=True,
            sources=(DOC, CODE, BOOT),
            rerank_model="picker",
            reranked=(DOC,),
        )
        assert [
            (r.score, r.slot, r.chosen) for r in offered.reasons_of(answer, ())
        ] == [
            (0.9, "overall", "picker"),
            (0.7, "follow-up search", ""),
            (None, "looked up", ""),
        ]

    def test_a_chunk_the_rerank_passed_over_came_through_a_follow_up(self) -> None:
        """/why said the rerank chose a chunk it dropped, with the first score."""
        from ish.application.answer import Answer

        offered = self._offered([Match(DOC, 0.9), Match(CODE, 0.6)], [Match(CODE, 0.4)])
        answer = Answer(
            parts=(),
            covered=True,
            sources=(DOC, CODE),
            rerank_model="picker",
            reranked=(DOC,),
        )
        assert [
            (r.chunk, r.score, r.slot, r.chosen) for r in offered.reasons_of(answer, ())
        ] == [
            (DOC, 0.9, "overall", "picker"),
            (CODE, 0.4, "follow-up search", ""),
        ]

    def test_with_no_rerank_the_first_search_stays_the_reason(self) -> None:
        from ish.application.answer import Answer

        offered = self._offered([Match(DOC, 0.9)], [Match(DOC, 0.3)])
        answer = Answer(parts=(), covered=True, sources=(DOC,))
        [reason] = offered.reasons_of(answer, ())
        assert (reason.score, reason.slot, reason.chosen) == (0.9, "overall", "")

    def test_a_pin_a_follow_up_found_keeps_its_score(self) -> None:
        from ish.application.answer import Answer

        offered = self._offered([], [Match(PINNED, 0.5)])
        answer = Answer(parts=(), covered=True, sources=(PINNED,))
        [reason] = offered.reasons_of(answer, (PINNED,))
        assert (reason.score, reason.slot) == (0.5, "pinned")

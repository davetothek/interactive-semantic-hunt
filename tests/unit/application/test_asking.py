"""Test the one answer path of every session, with the parts of each."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from ish.application import asking
from ish.application.answer import (
    UNCONFIRMED,
    Answer,
    AnswerBlock,
    SourceNumbers,
)
from ish.application.candidates import KINDS
from ish.application.chat import Reading
from ish.application.glossary import Glossary
from ish.application.grounding import NO_QUOTE
from ish.application.overview import Contents, Part, table
from ish.application.ports.chunk_source import ChunkSourceError
from ish.application.ports.language_model import (
    STATED,
    UNSUPPORTED,
    Block,
    Passage,
    Quote,
    Reply,
    Row,
    Verdicts,
)
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.domain.stop import Stopped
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


OVERVIEW = "What does this tree do?"
HELD = Contents(
    "All of the team.",
    (
        Part("ish-wiki", 1_200, "The pages of the team.", under="/ish-wiki"),
        Part("docs", 80, "The specifications.", under="/docs"),
    ),
)
WIKI_PAGE = replace(make_chunk("ish-wiki"), path=Path("ish-wiki/Home.md"))
DOCS_PAGE = replace(make_chunk("docs"), path=Path("docs/README.md"))


class Whole:
    """A session with two sources, which counts how often it says what it holds."""

    def __init__(self, held: Contents | Exception = HELD) -> None:
        self.held = held
        self.pages = [WIKI_PAGE, DOCS_PAGE]
        self.asked: list[str] = []
        # The text, the types, and the paths of each search.
        self.fetched: list[tuple[str, tuple[str, ...], str]] = []

    def contents(self, typed: str) -> Contents:
        self.asked.append(typed)
        if isinstance(self.held, Exception):
            raise self.held
        return self.held

    def fetch(
        self, text: str, kinds: Sequence[str], count: int, *, under: str = ""
    ) -> asking.Fetched:
        self.fetched.append((text, tuple(kinds), under))
        if not under:
            return asking.Fetched([Match(BOOT, 0.9)], "beside the tree")
        names = under.split(",")
        found = [p for p in self.pages if f"/{p.path.as_posix()}" in names]
        return asking.Fetched([Match(chunk, 0.5) for chunk in found])

    def ask(self, question: str = OVERVIEW, **given: Any) -> Answer:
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
            "read": lambda chunk: chunk.text,
            "contents": self.contents,
        }
        return asking.ask(question, fetch=self.fetch, **(keywords | given))


TABLE = table(HELD)


class TestAQuestionAboutTheWholeTree:
    """One README that ranked first stood for a server of six sources."""

    def test_the_table_of_ish_is_the_first_block(self) -> None:
        answer = Whole().ask()
        assert answer.covered
        assert answer.blocks[0] == TABLE
        assert answer.own == TABLE

    def test_the_model_reads_the_front_page_of_every_part(self) -> None:
        whole, model = Whole(), ChatModel()
        answer = whole.ask(model=model)
        assert answer.sources == (WIKI_PAGE, DOCS_PAGE)
        [(_question, sources)] = model.calls
        assert [source.text for source in sources] == [WIKI_PAGE.text, DOCS_PAGE.text]

    def test_one_search_gives_the_pages_of_every_part(self) -> None:
        """A search for each part took 28.7 s of a wait of 59 s."""
        whole = Whole()
        whole.ask()
        [(_text, _kinds, under)] = whole.fetched
        assert {"/ish-wiki/Home.md", "/docs/README.md"} < set(under.split(","))

    def test_the_title_of_a_page_names_its_part(self) -> None:
        model = ChatModel()
        Whole().ask(model=model)
        [(_question, sources)] = model.calls
        assert [source.title.split(": ")[0] for source in sources] == [
            "doc, front page of `ish-wiki`",
            "doc, front page of `docs`",
        ]

    def test_the_model_reads_which_parts_have_a_page(self) -> None:
        whole, model = Whole(), ChatModel()
        whole.pages = [DOCS_PAGE]
        whole.ask(model=model)
        [(question, _sources)] = model.calls
        assert "front page of these parts: `docs`." in question
        assert "leave summary empty" in question

    def test_a_brief_answer_asks_for_one_short_text(self) -> None:
        model = ChatModel()
        Whole().ask(model=model, brief=True)
        assert "Put one sentence for each of them in summary" in model.calls[0][0]

    def test_the_model_reads_what_the_reader_sees(self) -> None:
        model = ChatModel()
        Whole().ask(model=model)
        [(question, _sources)] = model.calls
        assert question.startswith(f"{OVERVIEW}\n\n")
        assert "`docs` | The specifications. | 80" in question

    def test_the_words_of_the_model_follow_with_their_citations(self) -> None:
        answer = Whole().ask()
        assert [block.kind for block in answer.blocks] == ["table", "prose"]
        assert answer.blocks[1].parts == answer.parts
        assert answer.parts[0].cites == (WIKI_PAGE,)

    def test_the_layout_of_the_model_follows_as_it_is(self) -> None:
        passage = Passage("It holds pages.", ("1",))
        reply = Reply((passage,), True, blocks=(Block("summary", passages=(passage,)),))
        answer = Whole().ask(model=ChatModel(reply))
        assert [block.kind for block in answer.blocks] == ["table", "summary"]

    def test_a_model_that_finds_nothing_leaves_the_table(self) -> None:
        answer = Whole().ask(model=ChatModel(Reply((), covered=False)))
        assert answer.covered
        assert answer.blocks == (TABLE,)
        assert answer.parts == ()

    @pytest.mark.parametrize("verdict", [STATED, UNSUPPORTED])
    def test_the_check_reads_the_claims_of_the_model_alone(self, verdict: str) -> None:
        """The table cites nothing, and a claim with no source fails the check."""

        class Judge(ChatModel):
            def __init__(self, reply: Reply) -> None:
                super().__init__(reply)
                self.checked: list[str] = []

            def check(self, claims):
                self.checked += [claim.text for claim in claims]
                return Verdicts(tuple(verdict for _ in claims))

            def step(self, question, sources, *_given, **_named):
                # The turn to repair a claim gives the same claim again.
                return self.answer(question, sources)

        said = "It holds pages."
        quote = Quote("1", WIKI_PAGE.text)
        reply = Reply((Passage(said, ("1",), (quote,)),), covered=True)
        judge = Judge(reply)
        answer = Whole().ask(model=judge, judge=judge)
        assert set(judge.checked) == {said}
        assert (answer.covered, answer.own) == (True, TABLE)
        held = verdict == STATED
        assert [part.text for part in answer.parts] == [said] * held
        assert [part.text for part in answer.unconfirmed] == [said] * (not held)

    def test_no_front_page_asks_no_model(self) -> None:
        whole, model = Whole(), ChatModel()
        whole.pages = []
        answer = whole.ask(model=model)
        assert (answer.covered, answer.blocks) == (True, (TABLE,))
        assert model.calls == []
        assert "" not in [under for _text, _kinds, under in whole.fetched]

    def test_the_table_streams_before_any_search(self) -> None:
        whole = Whole()
        shown: list[tuple[AnswerBlock, int]] = []
        answer = whole.ask(on_block=lambda b: shown.append((b, len(whole.fetched))))
        assert shown == [(TABLE, 0)]
        assert answer.blocks[0] is shown[0][0]

    def test_no_model_chooses_among_the_pages(self) -> None:
        picker = FakeReranker(("1",))
        answer = Whole().ask(reranker=picker)
        assert picker.calls == []
        assert answer.sources == (WIKI_PAGE, DOCS_PAGE)

    def test_why_names_the_front_page(self) -> None:
        answer = Whole().ask()
        assert [(r.slot, r.score) for r in answer.reasons] == [("front page", 0.5)] * 2

    @pytest.mark.parametrize("given", [{"turns": 3}, {"default_turns": 3}])
    def test_the_model_writes_once_with_no_search_of_its_own(self, given: Any) -> None:
        """A model searched for the parts with no page, and took what it found."""

        class Asking(ChatModel):
            def step(self, *_given, **_named):
                raise AssertionError("the model got a turn to search")

        whole = Whole()
        answer = whole.ask(model=Asking(), challenge=True, **given)
        assert len(whole.fetched) == 1
        assert (answer.turns, answer.searches) == (1, ())
        assert answer.sources == (WIKI_PAGE, DOCS_PAGE)

    @staticmethod
    def _opens_a_file(*blocks: Block) -> ChatModel:
        """Return a model that cites *blocks*, with a file that it opened itself."""
        said = tuple(passage for block in blocks for passage in block.passages)
        return ChatModel(Reply(said, covered=True, blocks=blocks))

    def test_a_claim_from_a_file_the_model_opened_is_unconfirmed(self) -> None:
        """It stood in the answer with no mark, as if a front page said it."""
        opened = ("boot.md:1-2",)
        blocks = (
            Block("summary", passages=(Passage("It boots.", opened),)),
            Block(
                "prose",
                passages=(Passage("Pages.", ("1",)), Passage("It runs.", opened)),
            ),
            Block(
                "table",
                columns=("Name", "Value"),
                rows=(Row(("a", "1"), ("2", *opened)), Row(("b", "2"), opened)),
            ),
            Block("table", columns=("Name",), rows=(Row(("c",), opened),)),
        )
        answer = Whole().ask(
            model=self._opens_a_file(*blocks), lookup=lambda ref: (BOOT, BOOT.text)
        )
        assert BOOT not in answer.sources
        assert [(b.kind, [p.text for p in b.parts]) for b in answer.blocks[1:]] == [
            ("prose", ["Pages."]),
            ("table", []),
        ]
        assert [row.cells for row in answer.blocks[2].rows] == [("a", "1")]
        assert [part.text for part in answer.parts] == ["Pages.", "a | 1"]
        assert [part.text for part in answer.unconfirmed] == [
            "It boots.",
            "It runs.",
            "Name: b; Value: 2",
            "Name: c",
        ]
        assert {(p.basis, p.note, p.cites) for p in answer.unconfirmed} == {
            (UNCONFIRMED, NO_QUOTE, ())
        }

    def test_an_answer_with_no_layout_follows_the_same_rule(self) -> None:
        passages = (
            Passage("In short, "),
            Passage("pages.", ("1",)),
            Passage(" It boots.", ("boot.md:1-2",)),
        )
        answer = Whole().ask(model=ChatModel(Reply(passages, covered=True)))
        assert [part.text for part in answer.parts] == ["In short, ", "pages."]
        assert [part.text for part in answer.unconfirmed] == [" It boots."]

    def test_no_claim_of_a_front_page_leaves_the_table(self) -> None:
        passage = Passage("It boots.", ("boot.md:1-2",))
        answer = Whole().ask(model=ChatModel(Reply((passage,), covered=True)))
        assert (answer.covered, answer.blocks, answer.parts) == (True, (TABLE,), ())
        assert [part.text for part in answer.unconfirmed] == ["It boots."]

    def test_a_streamed_block_reads_as_it_does_in_the_answer(self) -> None:
        """A window showed the claim, and the end of the answer took it back."""
        opened = Passage("It boots.", ("boot.md:1-2",))
        blocks = (
            Block("summary", passages=(opened,)),
            Block("prose", passages=(Passage("Pages.", ("1",)), opened)),
        )

        class Streaming(ChatModel):
            def answer(self, question, sources, *, on_block, **named):
                for block in blocks:
                    on_block(block)
                return super().answer(question, sources)

        said = tuple(p for block in blocks for p in block.passages)
        shown: list[AnswerBlock] = []
        model = Streaming(Reply(said, covered=True, blocks=blocks))
        answer = Whole().ask(model=model, on_block=shown.append)
        assert tuple(shown) == answer.blocks
        assert len(shown) == 2

    def test_a_later_question_that_names_a_server_is_no_overview(self) -> None:
        """A chat about one server got the table of the whole tree."""
        whole, asked = Whole(), "What does this server do?"
        reading = Reading(queries=(asked,), question=asked, later=True)
        assert whole.ask(reading=reading).own is None
        assert whole.asked == []
        assert whole.ask(reading=replace(reading, later=False)).own == TABLE
        assert whole.ask(asked).own == TABLE

    def test_a_pin_with_no_front_page_asks_no_model(self) -> None:
        """A pin alone says what no part is for."""
        whole, model = Whole(), ChatModel()
        whole.pages = []
        reading = Reading(queries=("x",), question=OVERVIEW, pinned=(PINNED,))
        answer = whole.ask(reading=reading, model=model)
        assert (answer.blocks, answer.sources, model.calls) == ((TABLE,), (), [])

    def test_the_wait_for_the_count_is_time_of_the_search(self, monkeypatch) -> None:
        ticks = iter([10.0, 15.0])
        monkeypatch.setattr(asking.time, "monotonic", lambda: next(ticks))
        answer = Whole().ask()
        assert dict(answer.timings)["searching"] >= 5.0
        assert answer.seconds >= 5.0

    def test_a_step_shows_before_the_count_and_below_the_table(self) -> None:
        whole = Whole()
        seen: list[str] = []

        def contents(typed: str) -> Contents:
            seen.append("count")
            return whole.contents(typed)

        whole.ask(
            contents=contents,
            on_step=lambda step: seen.append(str(step)),
            on_block=lambda block: seen.append(block.kind),
        )
        assert seen[:4] == ["Searching", "count", "table", "Searching"]

    def test_a_filter_of_the_question_stays_in_each_search(self) -> None:
        """``under`` gives way to the part, which is inside of it."""
        whole = Whole()
        typed = f"{OVERVIEW} under:docs/ label:hw lang:markdown type:doc"
        whole.ask(typed, type=("doc",))
        assert whole.asked == [typed]
        assert whole.fetched[0][:2] == (
            "What does this tree do? lang:markdown type:doc label:hw",
            ("doc",),
        )

    def test_a_pin_reads_first(self) -> None:
        reading = Reading(queries=("x",), question=OVERVIEW, pinned=(PINNED,))
        answer = Whole().ask("the history", reading=reading)
        assert answer.sources == (PINNED, WIKI_PAGE, DOCS_PAGE)

    def test_the_words_a_person_typed_decide_in_a_chat(self) -> None:
        whole, model = Whole(), ChatModel()
        asked = f"The history.\n\nQuestion: {OVERVIEW}"
        reading = Reading(("a query a model wrote",), (EARLIER,), question=OVERVIEW)
        answer = whole.ask(asked, reading=reading, model=model)
        assert answer.own == TABLE
        assert whole.asked == [OVERVIEW]
        assert [text for text, _kinds, _under in whole.fetched] == [OVERVIEW]
        assert model.calls[0][0].startswith(asked)
        # A source that the last answer cited says nothing of the whole tree.
        assert EARLIER not in answer.sources


class TestAnAnswerWithNoTable:
    """A question about something in the tree costs no count, and reads as ever."""

    def test_another_question_counts_nothing(self) -> None:
        whole = Whole()
        answer = whole.ask("what does this tree walker do")
        assert answer.own is None
        assert whole.asked == []

    def test_a_chat_that_names_no_typed_words_counts_nothing(self) -> None:
        whole = Whole()
        assert whole.ask(reading=Reading(queries=(OVERVIEW,))).own is None
        assert whole.asked == []

    def test_a_reading_of_chunks_alone_is_no_new_overview(self) -> None:
        whole = Whole()
        answer = whole.ask(reading=Reading(only=(BOOT,), question=OVERVIEW))
        assert (answer.own, answer.sources) == (None, (BOOT,))
        assert whole.asked == []

    def test_a_session_that_gives_no_contents_answers(self) -> None:
        assert Whole().ask(contents=None).sources == (BOOT,)

    def test_a_tree_that_counts_nothing_answers(self) -> None:
        answer = Whole(Contents("All of the team.")).ask()
        assert (answer.own, answer.sources) == (None, (BOOT,))

    def test_a_tree_with_no_index_gives_no_table_of_zeros(self) -> None:
        """The answer said that the sources cover it, with 0 in each row."""
        whole = Whole(replace(HELD, sources=(Part("docs", 0, under="/docs"),)))
        whole.fetch = lambda *given, **named: asking.Fetched([])  # type: ignore[method-assign]
        answer = whole.ask()
        assert (answer.covered, answer.own, answer.blocks) == (False, None, ())

    @pytest.mark.parametrize("error", [ChunkSourceError("no about"), OSError("down")])
    def test_a_server_that_does_not_say_what_it_holds(self, error, caplog) -> None:
        answer = Whole(error).ask()
        assert (answer.own, answer.sources) == (None, (BOOT,))
        assert str(error) in caplog.text

    def test_a_stop_ends_the_answer(self) -> None:
        with pytest.raises(Stopped):
            Whole(Stopped()).ask()


class TestTheFullAnswerOfAnOverview:
    """``/more`` keeps the table that the short answer showed, with no new count."""

    def test_it_opens_with_the_same_table(self) -> None:
        whole, model = Whole(), ChatModel()
        shown: list[AnswerBlock] = []
        pages = ((DOCS_PAGE, "`docs`"),)
        reading = Reading(only=(DOCS_PAGE,), table=TABLE, pages=pages)
        answer = whole.ask(reading=reading, model=model, on_block=shown.append)
        assert shown == [TABLE]
        assert answer.own == TABLE
        assert answer.sources == (DOCS_PAGE,)
        [(question, sources)] = model.calls
        assert "`docs` | The specifications. | 80" in question
        assert "front page of these parts: `docs`." in question
        assert "front page of `docs`" in sources[0].title
        assert answer.pages == pages
        assert (whole.asked, whole.fetched) == ([], [])

    def test_a_table_alone_stays_the_answer(self) -> None:
        whole, model = Whole(), ChatModel()
        answer = whole.ask(reading=Reading(table=TABLE), model=model)
        assert (answer.covered, answer.blocks) == (True, (TABLE,))
        assert (model.calls, whole.fetched) == ([], [])

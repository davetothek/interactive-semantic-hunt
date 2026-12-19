"""Test the answer use case against a fake search and a fake model."""

import logging
from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.application.answer import AnswerQuestion
from ish.application.ports.language_model import Passage, Reply, Source
from ish.domain.chunk import Chunk
from ish.domain.match import Match


def make_chunk(name: str, text: str = "", line: int = 1) -> Chunk:
    # A text of its own for each name: two chunks of one text are copies.
    return Chunk(
        path=Path(f"/docs/{name}.adoc"),
        text=text or f"The text of {name}.",
        kind="section",
        language="asciidoc",
        symbol=name,
        start_line=line,
        end_line=line + 9,
    )


class FakeModel:
    """Record each call and answer with a fixed reply."""

    model_name = "fake"

    def __init__(self, reply: Reply | None = None) -> None:
        self.calls: list[tuple[str, list[Source]]] = []
        self.reply = reply or Reply(
            passages=(Passage("It starts at boot.", ("1",)),),
            covered=True,
            input_tokens=120,
            output_tokens=12,
        )

    def answer(self, question: str, sources: Sequence[Source]) -> Reply:
        self.calls.append((question, list(sources)))
        return self.reply


def searching(*chunks: Chunk):
    def search(question: str) -> list[Match]:
        return [Match(chunk, 1.0 - n / 10) for n, chunk in enumerate(chunks)]

    return search


class TestAnswer:
    def test_parts_cite_the_chunks_the_model_named(self) -> None:
        boot, other = make_chunk("boot"), make_chunk("other")
        answer = AnswerQuestion(search=searching(boot, other), model=FakeModel())
        result = answer.answer("how does it start")
        assert result.covered
        assert [p.text for p in result.parts] == ["It starts at boot."]
        assert result.parts[0].cites == (boot,)
        assert result.sources == (boot, other)

    def test_the_model_reads_only_the_search_results(self) -> None:
        model = FakeModel()
        boot = make_chunk("boot", text="The watchdog starts at boot.", line=12)
        AnswerQuestion(search=searching(boot), model=model).answer("  start?  ")
        question, sources = model.calls[0]
        assert question == "start?"
        assert sources == [
            Source(id="1", title="/docs/boot.adoc:12-21 boot", text=boot.text)
        ]

    def test_a_chunk_without_a_symbol_has_a_title_of_path_and_lines(self) -> None:
        model = FakeModel()
        plain = Chunk(Path("/docs/a.adoc"), "t", "section", "asciidoc", None, 3, 4)
        AnswerQuestion(search=searching(plain), model=model).answer("q")
        assert model.calls[0][1][0].title == "/docs/a.adoc:3-4"

    def test_the_cost_and_the_model_are_reported(self) -> None:
        result = AnswerQuestion(
            search=searching(make_chunk("a")), model=FakeModel()
        ).answer("q")
        assert (result.model, result.input_tokens, result.output_tokens) == (
            "fake",
            120,
            12,
        )

    def test_a_passage_may_cite_nothing(self) -> None:
        reply = Reply(passages=(Passage("In short:"),), covered=True)
        result = AnswerQuestion(
            search=searching(make_chunk("a")), model=FakeModel(reply)
        ).answer("q")
        assert result.parts[0].cites == ()


class TestNotCovered:
    """An answer the chunks do not support is not an answer."""

    def test_the_model_says_not_covered_and_the_closest_sources_remain(self) -> None:
        a, b = make_chunk("a"), make_chunk("b")
        reply = Reply(passages=(Passage("General knowledge.", ("1",)),), covered=False)
        result = AnswerQuestion(search=searching(a, b), model=FakeModel(reply)).answer(
            "q"
        )
        assert not result.covered
        assert result.parts == ()
        assert result.sources == (a, b)

    def test_no_search_results_asks_no_model(self) -> None:
        model = FakeModel()
        result = AnswerQuestion(search=searching(), model=model).answer("q")
        assert not result.covered
        assert result.sources == ()
        assert result.model == ""
        assert model.calls == []

    @pytest.mark.parametrize("question", ["", "   \n"])
    def test_an_empty_question_asks_nothing(self, question: str) -> None:
        model = FakeModel()
        searched: list[str] = []

        def search(q: str) -> list[Match]:
            searched.append(q)
            return []

        with pytest.raises(ValueError, match="empty"):
            AnswerQuestion(search=search, model=model).answer(question)
        assert searched == []
        assert model.calls == []


class TestBudget:
    def test_the_best_chunks_that_fit_are_kept_and_the_rest_counted(
        self, caplog
    ) -> None:
        model = FakeModel()
        first = make_chunk("first", text="x" * 6)
        long = make_chunk("long", text="x" * 10)
        short = make_chunk("short", text="x" * 4)
        caplog.set_level(logging.INFO, logger="ish.application.answer")
        result = AnswerQuestion(
            search=searching(first, long, short), model=model, budget_chars=10
        ).answer("q")
        assert result.sources == (first, short)
        assert result.dropped == 1
        assert [s.title.split()[-1] for s in model.calls[0][1]] == ["first", "short"]
        assert "1 chunks did not fit" in caplog.text

    def test_nothing_fits_asks_no_model(self) -> None:
        model = FakeModel()
        result = AnswerQuestion(
            search=searching(make_chunk("a", text="x" * 50)),
            model=model,
            budget_chars=10,
        ).answer("q")
        assert (result.covered, result.dropped, model.calls) == (False, 1, [])


class TestCitationsAreChecked:
    def test_a_citation_to_a_source_not_given_is_dropped_and_logged(
        self, caplog
    ) -> None:
        a = make_chunk("a")
        reply = Reply(passages=(Passage("Claim.", ("1", "7")),), covered=True)
        with caplog.at_level(logging.WARNING, logger="ish.application.answer"):
            result = AnswerQuestion(search=searching(a), model=FakeModel(reply)).answer(
                "q"
            )
        assert result.parts[0].cites == (a,)
        assert "cited source '7'" in caplog.text


class TestTextComesFromTheFile:
    """A stored index holds where a chunk is, not what it says.

    Every chunk a stored index returned had empty text, so the model read
    titles alone and answered nothing. The text is read from the file.
    """

    def _stored(self, path: Path, start: int, end: int) -> Chunk:
        return Chunk(path, "", "section", "asciidoc", "s", start, end)

    def test_the_model_reads_the_lines_from_the_file(self, tmp_path: Path) -> None:
        doc = tmp_path / "gate.adoc"
        doc.write_text("= Gate\n\nAdd the label.\nThen push.\n")
        model = FakeModel()
        AnswerQuestion(search=searching(self._stored(doc, 3, 4)), model=model).answer(
            "q"
        )
        assert model.calls[0][1][0].text == "Add the label.\nThen push.\n"

    def test_an_unreadable_chunk_is_left_out_and_counted(
        self, tmp_path: Path, caplog
    ) -> None:
        doc = tmp_path / "a.adoc"
        doc.write_text("= A\n\nText.\n")
        gone = self._stored(tmp_path / "gone.adoc", 1, 2)
        past_the_end = self._stored(doc, 50, 60)
        blank = self._stored(doc, 2, 2)
        kept = self._stored(doc, 3, 3)
        model = FakeModel()
        with caplog.at_level(logging.WARNING, logger="ish.application.answer"):
            result = AnswerQuestion(
                search=searching(gone, past_the_end, blank, kept), model=model
            ).answer("q")
        assert result.sources == (kept,)
        assert result.dropped == 3
        assert [s.text for s in model.calls[0][1]] == ["Text.\n"]
        assert "no readable text" in caplog.text

    def test_the_budget_counts_the_text_read(self, tmp_path: Path) -> None:
        doc = tmp_path / "a.adoc"
        doc.write_text("x" * 50 + "\n" + "y\n")
        long, short = self._stored(doc, 1, 1), self._stored(doc, 2, 2)
        result = AnswerQuestion(
            search=searching(long, short), model=FakeModel(), budget_chars=10
        ).answer("q")
        assert (result.sources, result.dropped) == ((short,), 1)


class FakeReranker:
    """Choose the given ids, and record what it was shown."""

    model_name = "picker"

    def __init__(self, ids: tuple[str, ...]) -> None:
        self.ids = ids
        self.calls: list[tuple[str, list[Source], int]] = []

    def select(self, question, candidates, limit):
        from ish.application.ports.language_model import Selection

        self.calls.append((question, list(candidates), limit))
        return Selection(ids=self.ids, input_tokens=300, output_tokens=5)


class TestRerank:
    """A wide search ranks the right source too low for a narrow one.

    Over a private tree, the expected section ranked 15th to 32nd for five
    of 21 questions, behind test cases that share the wording. A model that
    picks ten of fifty from the start of each chunk found all 21.
    """

    def test_the_answer_reads_only_the_chosen_chunks_in_the_chosen_order(
        self,
    ) -> None:
        a, b, c = (
            make_chunk("a", "A text"),
            make_chunk("b", "B text"),
            make_chunk("c", "C text"),
        )
        model, picker = FakeModel(), FakeReranker(("3", "1", "9"))
        result = AnswerQuestion(
            search=searching(a, b, c), model=model, reranker=picker, pick=2
        ).answer("q")
        assert [s.text for s in model.calls[0][1]] == ["C text", "A text"]
        assert result.sources == (c, a)
        assert (result.rerank_input_tokens, result.rerank_output_tokens) == (300, 5)
        assert picker.calls[0][2] == 2

    def test_the_picker_sees_the_start_of_each_readable_chunk(
        self, tmp_path: Path
    ) -> None:
        long = make_chunk("long", "word " * 200)
        blank = make_chunk("blank", "   ")
        picker = FakeReranker(("1",))
        AnswerQuestion(
            search=searching(long, blank), model=FakeModel(), reranker=picker
        ).answer("q")
        (shown,) = picker.calls[0][1]
        assert shown.id == "1"
        assert len(shown.text) == 300
        assert shown.title.endswith("long")

    def test_nothing_readable_asks_no_picker_and_no_model(self) -> None:
        model, picker = FakeModel(), FakeReranker(("1",))
        result = AnswerQuestion(
            search=searching(make_chunk("blank", " ")), model=model, reranker=picker
        ).answer("q")
        assert (picker.calls, model.calls, result.covered) == ([], [], False)

    def test_a_picker_that_chooses_nothing_asks_no_model(self) -> None:
        model = FakeModel()
        result = AnswerQuestion(
            search=searching(make_chunk("a")),
            model=model,
            reranker=FakeReranker(()),
        ).answer("q")
        assert model.calls == []
        assert not result.covered
        assert result.rerank_input_tokens == 300


class TestTheChunksOfASearchAreNamedFirst:
    """A tree on a server sends the files of a search together, not one a read.

    The first question after a server started waited for 44 fetches, one
    for each file and include it read.
    """

    def test_each_search_names_its_unread_chunks_before_the_first_read(
        self,
    ) -> None:
        start, found = make_chunk("start", "Spec."), make_chunk("found", "Handler.")
        calls: list[str] = []

        def prefetch(chunks) -> None:
            calls.append("prefetch " + " ".join(c.symbol for c in chunks))

        def read(chunk: Chunk) -> str:
            calls.append("read " + chunk.symbol)
            return chunk.text

        AnswerQuestion(
            search=routed(start, the_handler=[start, found]),
            model=FakeAgent(("the handler",)),
            turns=1,
            read=read,
            prefetch=prefetch,
        ).answer("q")
        assert calls == [
            "prefetch start",
            "read start",
            "prefetch found",
            "read found",
        ]

    def test_a_search_of_chunks_read_before_names_nothing(self) -> None:
        start = make_chunk("start", "Spec.")
        named: list[list[Chunk]] = []
        AnswerQuestion(
            search=routed(start, again=[start]),
            model=FakeAgent(("again",)),
            turns=1,
            prefetch=lambda chunks: named.append(list(chunks)),
        ).answer("q")
        assert named == [[start]]


class FakeAgent:
    """Ask for the queued searches, one turn each, then answer."""

    model_name = "agent"

    def __init__(self, *turns: tuple[str, ...]) -> None:
        self.turns = list(turns)
        self.calls: list[tuple[list[Source], list[str], int]] = []

    def step(self, question, sources, searched, turns_left):
        self.calls.append((list(sources), list(searched), turns_left))
        if self.turns and turns_left > 0:
            return Reply(
                passages=(),
                covered=False,
                input_tokens=10,
                output_tokens=2,
                searches=self.turns.pop(0),
            )
        last = sources[-1].id
        return Reply(
            passages=(Passage("Found it.", (last,)),),
            covered=True,
            input_tokens=10,
            output_tokens=2,
        )


def routed(*first: Chunk, **by_query: list[Chunk]):
    def search(query: str) -> list[Match]:
        chunks = by_query.get(query.replace(" ", "_"), first)
        return [Match(c, 1.0) for c in chunks]

    return search


class TestFollowUpSearches:
    """The model may ask for searches before it answers, up to a limit."""

    def test_a_search_adds_new_chunks_and_the_answer_cites_them(self) -> None:
        start, found = make_chunk("start", "Spec."), make_chunk("found", "Handler.")
        agent = FakeAgent(("the handler",))
        result = AnswerQuestion(
            search=routed(start, the_handler=[start, found]), model=agent, turns=3
        ).answer("q")
        assert result.searches == ("the handler",)
        assert result.turns == 2
        assert result.sources == (start, found)
        assert result.parts[0].cites == (found,)
        assert [s.id for s in agent.calls[1][0]] == ["1", "2"]
        assert agent.calls[1][1] == ["the handler"]
        assert (result.input_tokens, result.output_tokens) == (20, 4)

    def test_the_last_turn_has_no_searches_left(self) -> None:
        agent = FakeAgent(("a",), ("b",), ("c",))
        result = AnswerQuestion(
            search=routed(make_chunk("x")), model=agent, turns=2
        ).answer("q")
        assert [turns_left for _, _, turns_left in agent.calls] == [2, 1, 0]
        assert result.searches == ("a", "b")
        assert result.covered

    def test_a_model_that_still_asks_on_the_last_turn_is_not_covered(self) -> None:
        class Asker:
            model_name = "asker"

            def step(self, question, sources, searched, turns_left):
                return Reply(passages=(), covered=True, searches=("more",))

        result = AnswerQuestion(
            search=routed(make_chunk("x")), model=Asker(), turns=1
        ).answer("q")
        assert not result.covered
        assert result.turns == 2

    def test_a_repeated_query_runs_once(self) -> None:
        runs: list[str] = []

        def search(query: str) -> list[Match]:
            runs.append(query)
            return [Match(make_chunk("x"), 1.0)]

        agent = FakeAgent(("same", "same", "other", "4th", "5th"), ("same",))
        result = AnswerQuestion(search=search, model=agent, turns=3).answer("q")
        assert runs == ["q", "same", "other", "4th"]
        assert result.searches == ("same", "other", "4th")

    def test_follow_up_chunks_keep_to_the_budget(self) -> None:
        start = make_chunk("start", "x" * 6)
        big, small = make_chunk("big", "y" * 9), make_chunk("small", "z" * 3)
        agent = FakeAgent(("more",))
        result = AnswerQuestion(
            search=routed(start, more=[big, small]),
            model=agent,
            turns=1,
            budget_chars=10,
        ).answer("q")
        assert result.sources == (start, small)

    def test_a_follow_up_search_adds_at_most_its_chunks(self) -> None:
        start = make_chunk("start", "s")
        more = [make_chunk(f"m{n}", f"t{n}") for n in range(4)]
        result = AnswerQuestion(
            search=routed(start, more=more),
            model=FakeAgent(("more",)),
            turns=1,
            search_chunks=2,
        ).answer("q")
        assert result.sources == (start, *more[:2])

    def test_no_turns_answers_in_one_call(self) -> None:
        model = FakeModel()
        result = AnswerQuestion(search=searching(make_chunk("a")), model=model).answer(
            "q"
        )
        assert (result.turns, result.searches, len(model.calls)) == (1, (), 1)


class TestLayoutCarriesChunks:
    def test_blocks_and_rows_cite_chunks_and_drop_unknown_ids(self) -> None:
        from ish.application.ports.language_model import Block, Row

        a = make_chunk("a")
        reply = Reply(
            passages=(Passage("Short.", ("1",)),),
            covered=True,
            blocks=(
                Block("summary", passages=(Passage("Short.", ("1",)),)),
                Block(
                    "table",
                    heading="Regs",
                    columns=("N",),
                    rows=(Row(("x",), ("1", "9")),),
                ),
            ),
        )
        result = AnswerQuestion(search=searching(a), model=FakeModel(reply)).answer("q")
        summary, table = result.blocks
        assert summary.parts[0].cites == (a,)
        assert (table.heading, table.columns) == ("Regs", ("N",))
        assert table.rows[0].cells == ("x",)
        assert table.rows[0].cites == (a,)

    def test_a_reply_not_covered_has_no_layout(self) -> None:
        from ish.application.ports.language_model import Block

        reply = Reply(
            passages=(Passage("x"),),
            covered=False,
            blocks=(Block("summary", passages=(Passage("x"),)),),
        )
        result = AnswerQuestion(
            search=searching(make_chunk("a")), model=FakeModel(reply)
        ).answer("q")
        assert result.blocks == ()


class TestProgress:
    """A model call takes seconds, so the use case says what it is doing."""

    def test_each_step_renders_as_a_line(self) -> None:
        from ish.application.answer import (
            CHOOSING,
            FOLLOWING,
            READING,
            SEARCHING,
            WRITING,
            AnswerStep,
        )

        assert str(AnswerStep(SEARCHING)) == "Searching"
        assert str(AnswerStep(CHOOSING, count=50, model="haiku")) == (
            "haiku choosing what to read from 50 chunks"
        )
        assert str(AnswerStep(READING, count=10)) == "Reading 10 chunks"
        assert str(AnswerStep(FOLLOWING, query="the handler")) == (
            "Searching again: the handler"
        )
        assert str(AnswerStep(WRITING, model="haiku")) == "haiku writing the answer"
        assert str(AnswerStep(WRITING, model="haiku", turn=2, turns=4)) == (
            "haiku writing the answer, turn 2 of 4"
        )

    def test_each_step_renders_as_it_reads_after_it_ran(self) -> None:
        from ish.application.answer import (
            CHECKING,
            CHOOSING,
            FOLLOWING,
            READING,
            SEARCHING,
            WRITING,
            AnswerStep,
        )

        assert AnswerStep(SEARCHING).done == "searched"
        assert AnswerStep(CHOOSING, count=50).done == "chose from 50 chunks"
        assert AnswerStep(READING, count=10).done == "read 10 chunks"
        assert AnswerStep(READING, count=1).done == "read 1 chunk"
        assert AnswerStep(FOLLOWING, query="the handler").done == (
            "searched again: the handler"
        )
        assert AnswerStep(CHECKING, model="haiku").done == "checked the claims"
        assert AnswerStep(WRITING, model="haiku").done == "wrote the answer"

    def test_a_plain_answer_searches_reads_and_writes(self) -> None:
        steps: list = []
        AnswerQuestion(
            search=searching(make_chunk("a")), model=FakeModel(), on_step=steps.append
        ).answer("q")
        assert [s.stage for s in steps] == ["searching", "reading", "writing"]
        assert steps[1].count == 1 and steps[2].model == "fake"

    def test_a_rerank_reports_what_it_chooses_from(self) -> None:
        steps: list = []
        AnswerQuestion(
            search=searching(make_chunk("a"), make_chunk("b")),
            model=FakeModel(),
            reranker=FakeReranker(("1",)),
            on_step=steps.append,
        ).answer("q")
        assert [s.stage for s in steps] == [
            "searching",
            "choosing",
            "reading",
            "writing",
        ]
        assert (steps[1].count, steps[1].model, steps[2].count) == (2, "picker", 1)

    def test_follow_up_turns_report_each_search_and_turn(self) -> None:
        steps: list = []
        agent = FakeAgent(("the handler",))
        AnswerQuestion(
            search=routed(make_chunk("x")), model=agent, turns=2, on_step=steps.append
        ).answer("q")
        assert [(s.stage, s.turn, s.query) for s in steps] == [
            ("searching", 0, ""),
            ("reading", 0, ""),
            ("writing", 1, ""),
            ("following", 0, "the handler"),
            ("writing", 2, ""),
        ]
        assert steps[2].turns == 3


class Ticks:
    """A clock that moves one second each time it is read."""

    def __init__(self) -> None:
        self.now = -1.0

    def __call__(self) -> float:
        self.now += 1.0
        return self.now


class TestTimings:
    """An answer says how many seconds each stage took, and the whole."""

    def test_each_stage_is_timed_in_the_order_it_first_ran(self) -> None:
        a, b = make_chunk("a", "Alpha."), make_chunk("b", "Beta.")
        result = AnswerQuestion(
            search=searching(a, b),
            model=FakeModel(),
            reranker=FakeReranker(("1",)),
            clock=Ticks(),
        ).answer("q")
        # One second for each call. Each chunk is read once, before the
        # rerank, and the answer reads the chosen one from that text.
        assert result.timings == (
            ("searching", 1.0),
            ("reading", 2.0),
            ("choosing", 1.0),
            ("writing", 1.0),
        )
        assert result.seconds > sum(seconds for _, seconds in result.timings)

    def test_a_follow_up_search_is_timed_apart(self) -> None:
        start, found = make_chunk("start", "Spec."), make_chunk("found", "Handler.")
        result = AnswerQuestion(
            search=routed(start, the_handler=[start, found]),
            model=FakeAgent(("the handler",)),
            turns=3,
            clock=Ticks(),
        ).answer("q")
        timings = dict(result.timings)
        assert timings["following"] == 1.0
        assert timings["writing"] == 2.0

    def test_the_rerank_model_is_named_when_it_chose(self) -> None:
        a = make_chunk("a", "Alpha.")
        chosen = AnswerQuestion(
            search=searching(a), model=FakeModel(), reranker=FakeReranker(("1",))
        ).answer("q")
        plain = AnswerQuestion(search=searching(a), model=FakeModel()).answer("q")
        assert (chosen.rerank_model, plain.rerank_model) == ("picker", "")

    def test_an_answer_with_nothing_found_is_still_timed(self) -> None:
        result = AnswerQuestion(
            search=searching(), model=FakeModel(), clock=Ticks()
        ).answer("q")
        assert result.timings == (("searching", 1.0),)
        assert result.seconds == 3.0


class TestTerms:
    """An acronym is named only with a meaning a source writes.

    A model asked to expand the acronyms of an answer may expand one from
    what it knows. The answer keeps a meaning only when a source it read
    writes it, so nothing invented reaches the reader.
    """

    def _answer(self, terms, *chunks, blocks=()):
        from ish.application.ports.language_model import Passage, Reply

        reply = Reply(
            passages=(Passage("AE and the AGC loop set the EV.", ("1",)),),
            covered=True,
            blocks=blocks,
            terms=tuple(terms),
        )
        return AnswerQuestion(search=searching(*chunks), model=FakeModel(reply)).answer(
            "q"
        )

    def test_a_meaning_a_source_writes_is_kept_and_cited(self) -> None:
        from ish.application.ports.language_model import Term

        doc = make_chunk("ae", "The AE (Automatic  Exposure) block runs first.")
        result = self._answer([Term("AE", "automatic exposure", ("1",))], doc)
        (term,) = result.terms
        assert (term.term, term.meaning, term.cites) == (
            "AE",
            "automatic exposure",
            (doc,),
        )

    def test_a_meaning_no_source_writes_is_dropped(self) -> None:
        from ish.application.ports.language_model import Term

        doc = make_chunk("ae", "The AE block runs first.")
        result = self._answer([Term("AE", "Auto Exposure", ("1",))], doc)
        assert result.terms == ()

    def test_a_wrong_citation_moves_to_the_source_that_writes_it(self) -> None:
        from ish.application.ports.language_model import Term

        first = make_chunk("a", "The AE block runs first.")
        second = make_chunk("b", "AGC stands for Automatic Gain Control.")
        result = self._answer(
            [Term("AGC", "Automatic Gain Control", ("1",))], first, second
        )
        assert result.terms[0].cites == (second,)

    def test_a_term_the_answer_does_not_use_is_dropped(self) -> None:
        from ish.application.ports.language_model import Term

        doc = make_chunk("a", "ISP means Image Signal Processor.")
        result = self._answer([Term("ISP", "Image Signal Processor", ("1",))], doc)
        assert result.terms == ()

    def test_a_meaning_that_repeats_the_term_is_dropped(self) -> None:
        from ish.application.ports.language_model import Term

        doc = make_chunk("a", "The EV is set.")
        result = self._answer([Term("EV", "ev", ("1",))], doc)
        assert result.terms == ()

    def test_one_entry_for_each_term_sorted_by_term(self) -> None:
        from ish.application.ports.language_model import Term

        doc = make_chunk("a", "AE is Auto Exposure, and EV is Exposure Value.")
        result = self._answer(
            [
                Term("EV", "Exposure Value", ("1",)),
                Term("AE", "Auto Exposure", ("1",)),
                Term("AE", "Auto Exposure", ("1",)),
            ],
            doc,
        )
        assert [t.term for t in result.terms] == ["AE", "EV"]

    def test_a_term_in_a_table_cell_counts_as_used(self) -> None:
        from ish.application.ports.language_model import Block, Row, Term

        doc = make_chunk("a", "SNR is the Signal to Noise Ratio.")
        table = Block("table", columns=("Name",), rows=(Row(("SNR",), ("1",)),))
        result = self._answer(
            [Term("SNR", "Signal to Noise Ratio", ("1",))], doc, blocks=(table,)
        )
        assert [t.term for t in result.terms] == ["SNR"]

    def test_an_uncovered_answer_has_no_terms(self) -> None:
        from ish.application.ports.language_model import Reply, Term

        doc = make_chunk("a", "AE is Auto Exposure.")
        reply = Reply(passages=(), covered=False, terms=(Term("AE", "Auto Exposure"),))
        result = AnswerQuestion(search=searching(doc), model=FakeModel(reply)).answer(
            "q"
        )
        assert result.terms == ()

    def test_follow_up_turns_keep_the_terms_of_the_last_reply(self) -> None:
        from ish.application.ports.language_model import Passage, Reply, Term

        doc = make_chunk("a", "AE is Auto Exposure.")

        class Agent:
            model_name = "agent"

            def step(self, question, sources, searched, turns_left):
                return Reply(
                    passages=(Passage("AE runs.", ("1",)),),
                    covered=True,
                    terms=(Term("AE", "Auto Exposure", ("1",)),),
                )

        result = AnswerQuestion(search=searching(doc), model=Agent(), turns=2).answer(
            "q"
        )
        assert [t.meaning for t in result.terms] == ["Auto Exposure"]


class TestTermsFromTheTree:
    """An acronym the sources of an answer do not spell out takes its
    meaning from where the tree does, cited to that chunk."""

    def _reply(self, text: str, terms=()):
        from ish.application.ports.language_model import Passage, Reply

        return Reply(
            passages=(Passage(text, ("1",)),), covered=True, terms=tuple(terms)
        )

    def test_a_definition_elsewhere_in_the_tree_names_the_acronym(self) -> None:
        from ish.application.glossary import Glossary

        glossary = Glossary()
        defining = make_chunk("glossary", "x")
        glossary.add(defining, "| AGC | Automatic Gain Control |")
        doc = make_chunk("spec", "The AGC loop runs.")
        result = AnswerQuestion(
            search=searching(doc),
            model=FakeModel(self._reply("The AGC loop runs.")),
            glossary=glossary,
        ).answer("q")
        (term,) = result.terms
        assert (term.term, term.meaning, term.cites) == (
            "AGC",
            "Automatic Gain Control",
            (defining,),
        )

    def test_a_text_the_answer_read_fills_the_glossary(self) -> None:
        doc = make_chunk("spec", "The Auto Exposure (AE) block runs first.")
        result = AnswerQuestion(
            search=searching(doc), model=FakeModel(self._reply("AE runs first."))
        ).answer("q")
        assert [(t.term, t.meaning) for t in result.terms] == [("AE", "Auto Exposure")]

    def test_the_meaning_the_model_took_from_its_sources_wins(self) -> None:
        from ish.application.glossary import Glossary
        from ish.application.ports.language_model import Term

        glossary = Glossary()
        glossary.add(make_chunk("far"), "Application Engineer (AE)")
        doc = make_chunk("spec", "AE means auto exposure here.")
        result = AnswerQuestion(
            search=searching(doc),
            model=FakeModel(
                self._reply("AE runs.", [Term("AE", "auto exposure", ("1",))])
            ),
            glossary=glossary,
        ).answer("q")
        assert [t.meaning for t in result.terms] == ["auto exposure"]

    def test_an_answer_names_at_most_max_terms(self) -> None:
        from ish.application.answer import MAX_TERMS
        from ish.application.glossary import Glossary

        glossary = Glossary()
        names = [f"A{letter}" for letter in "BCDEFGHIJKLMNOPQRSTUVWXYZ"]
        for name in names:
            glossary.add(make_chunk(name), f"A {name[1]}word ({name})")
        doc = make_chunk("spec", "x")
        result = AnswerQuestion(
            search=searching(doc),
            model=FakeModel(self._reply(" ".join(names))),
            glossary=glossary,
        ).answer("q")
        assert len(result.terms) == MAX_TERMS


class TestOneCopyOfATextIsRead:
    """A tree can hold one section in several files, word for word.

    On a firmware tree, 15 of the 50 candidates for one question repeated
    another candidate, so the rerank chose among fewer texts than it saw.
    """

    def test_a_copy_leaves_the_candidates_and_is_named_in_the_title(self) -> None:
        first = make_chunk("imaging", "The mode  starts at reset.")
        copy = make_chunk("structural", "the mode starts at RESET.")
        other = make_chunk("other", "Another text.")
        reranker = FakeReranker(("1", "2"))
        model = FakeModel()
        result = AnswerQuestion(
            search=searching(first, copy, other), model=model, reranker=reranker
        ).answer("q")
        previews = reranker.calls[0][1]
        assert [s.title.split(" ")[0] for s in previews] == [
            "/docs/imaging.adoc:1-10",
            "/docs/other.adoc:1-10",
        ]
        assert previews[0].title.endswith(
            "(the same text is also in /docs/structural.adoc:1-10)"
        )
        assert result.sources == (first, other)

    def test_a_follow_up_search_reads_no_copy_of_a_text_it_read(self) -> None:
        start = make_chunk("start", "Spec.")
        again = make_chunk("again", "spec.")
        found = make_chunk("found", "Handler.")
        agent = FakeAgent(("the handler",))
        result = AnswerQuestion(
            search=routed(start, the_handler=[again, found]), model=agent, turns=1
        ).answer("q")
        assert result.sources == (start, found)

    def test_a_chunk_with_no_text_is_no_copy_of_another(self) -> None:
        empty, blank = make_chunk("empty"), make_chunk("blank")
        result = AnswerQuestion(
            search=searching(empty, blank), model=FakeModel(), read=lambda c: None
        ).answer("q")
        assert result.dropped == 2


class TestTheTitleNamesTheType:
    def test_each_source_names_its_type_first(self) -> None:
        doc, code = make_chunk("spec", "Spec."), make_chunk("main", "int main;")
        model = FakeModel()
        AnswerQuestion(
            search=searching(doc, code),
            model=model,
            kind_of=lambda c: "code" if c is code else "doc",
        ).answer("q")
        assert [s.title for s in model.calls[0][1]] == [
            "doc: /docs/spec.adoc:1-10 spec",
            "code: /docs/main.adoc:1-10 main",
        ]


class TestCost:
    """An answer adds up what the rerank and each turn of the model cost."""

    def test_the_rerank_and_the_answer_add_up(self) -> None:
        from dataclasses import replace

        from ish.application.ports.language_model import Selection

        class PricedReranker(FakeReranker):
            def select(self, question, candidates, limit):
                return Selection(ids=("1",), cost_usd=0.002)

        model = FakeModel()
        model.reply = replace(model.reply, cost_usd=0.01)
        result = AnswerQuestion(
            search=searching(make_chunk("a")),
            model=model,
            reranker=PricedReranker(()),
        ).answer("q")
        assert result.cost_usd == pytest.approx(0.012)

    def test_each_turn_adds_its_cost(self) -> None:
        from dataclasses import replace

        class PricedAgent(FakeAgent):
            def step(self, question, sources, searched, turns_left):
                return replace(
                    super().step(question, sources, searched, turns_left),
                    cost_usd=0.01,
                )

        result = AnswerQuestion(
            search=routed(make_chunk("x")), model=PricedAgent(("more",)), turns=2
        ).answer("q")
        assert result.turns == 2
        assert result.cost_usd == pytest.approx(0.02)

    def test_a_rerank_that_finds_nothing_readable_costs_nothing(self) -> None:
        result = AnswerQuestion(
            search=searching(make_chunk("a")),
            model=FakeModel(),
            reranker=FakeReranker(("1",)),
            read=lambda c: None,
        ).answer("q")
        assert result.cost_usd == 0.0


class TestStreamedBlocks:
    """A block streams with its citations as chunks, as the answer holds it."""

    class Streaming:
        model_name = "streaming"

        def __init__(self, turns: int = 0) -> None:
            from ish.application.ports.language_model import Block

            self.block = Block("summary", passages=(Passage("Boot.", ("1", "9")),))

        def _reply(self, searches=()):
            return Reply(
                passages=self.block.passages,
                covered=True,
                blocks=(self.block,),
                searches=searches,
            )

        def answer(self, question, sources, on_block=None):
            if on_block is not None:
                on_block(self.block)
            return self._reply()

        def step(self, question, sources, searched, turns_left, on_block=None):
            if on_block is not None:
                on_block(self.block)
            return self._reply()

    @pytest.mark.parametrize("turns", [0, 1])
    def test_a_streamed_block_is_the_block_of_the_answer(self, turns) -> None:
        boot = make_chunk("boot")
        shown: list = []
        result = AnswerQuestion(
            search=searching(boot),
            model=self.Streaming(),
            turns=turns,
            on_block=shown.append,
        ).answer("q")
        # The id the model was not given leaves the citation, as it does
        # in the answer.
        assert shown == list(result.blocks)
        assert shown[0].parts[0].cites == (boot,)

    @pytest.mark.parametrize(("turns", "streams"), [(1, True), (2, False)])
    def test_a_challenge_stops_the_stream_only_when_it_can_run(
        self, turns: int, streams: bool
    ) -> None:
        """With one turn no challenge can run, and the answer still did not stream."""

        class Challenged(self.Streaming):
            def step(self, question, sources, searched, turns_left, **named):
                return super().step(
                    question, sources, searched, turns_left, named.get("on_block")
                )

        shown: list = []
        AnswerQuestion(
            search=searching(make_chunk("boot")),
            model=Challenged(),
            turns=turns,
            challenge=True,
            on_block=shown.append,
        ).answer("q")
        assert bool(shown) is streams

    def test_no_reader_asks_the_model_for_no_stream(self) -> None:
        calls: list = []

        class Model(self.Streaming):
            def answer(self, question, sources, **named):
                calls.append(named)
                return self._reply()

        AnswerQuestion(search=searching(make_chunk("a")), model=Model()).answer("q")
        assert calls == [{}]


class TestSizesOfAnAnswer:
    """Each size of an answer is a parameter, so a setting can change it."""

    def test_a_turn_runs_at_most_its_searches(self) -> None:
        runs: list[str] = []

        def search(query: str) -> list[Match]:
            runs.append(query)
            return [Match(make_chunk(query), 1.0)]

        AnswerQuestion(
            search=search,
            model=FakeAgent(("a", "b", "c")),
            turns=1,
            searches_a_turn=2,
        ).answer("q")
        assert runs == ["q", "a", "b"]

    def test_the_rerank_reads_the_start_it_is_given(self) -> None:
        reranker = FakeReranker(("1",))
        AnswerQuestion(
            search=searching(make_chunk("a", "abcdefghij")),
            model=FakeModel(),
            reranker=reranker,
            preview_chars=4,
        ).answer("q")
        assert reranker.calls[0][1][0].text == "abcd"


class TestAConversation:
    """The calls of one answer, or of one chat, name their conversation."""

    def test_each_call_names_the_conversation(self) -> None:
        seen: list[dict] = []

        class Named(FakeModel):
            def answer(self, question, sources, **named):
                seen.append(named)
                return super().answer(question, sources)

        AnswerQuestion(
            search=searching(make_chunk("a")), model=Named(), conversation="c1"
        ).answer("q")
        assert seen == [{"conversation": "c1"}]

    def test_no_conversation_names_none(self) -> None:
        seen: list[dict] = []

        class Named(FakeModel):
            def answer(self, question, sources, **named):
                seen.append(named)
                return super().answer(question, sources)

        AnswerQuestion(search=searching(make_chunk("a")), model=Named()).answer("q")
        assert seen == [{}]

    def test_a_chunk_keeps_its_id_over_the_answers_of_a_chat(self) -> None:
        """One session shows the model the sources of every question of a chat."""
        from ish.application.answer import SourceNumbers

        first, second, third = make_chunk("a"), make_chunk("b"), make_chunk("c")
        numbers = SourceNumbers()
        model = FakeModel(
            Reply(passages=(Passage("It resets.", ("3",)),), covered=True)
        )
        AnswerQuestion(
            search=searching(first, second), model=model, numbers=numbers
        ).answer("q1")
        answer = AnswerQuestion(
            search=searching(third, first), model=model, numbers=numbers
        ).answer("q2")
        assert [s.id for s in model.calls[1][1]] == ["3", "1"]
        assert answer.parts[0].cites == (third,)

    def test_the_numbers_of_a_chat_start_at_one(self) -> None:
        from ish.application.answer import SourceNumbers

        numbers = SourceNumbers()
        a, b = make_chunk("a"), make_chunk("b")
        assert (numbers.of(a), numbers.of(b), numbers.of(a)) == ("1", "2", "1")


class TestAPinnedChunk:
    """A chat pins a source, and each next answer reads it, whatever it finds."""

    def test_a_pin_reads_first_past_the_choice_of_the_rerank(self) -> None:
        a, b, pinned = (
            make_chunk("a", "A text"),
            make_chunk("b", "B text"),
            make_chunk("pinned", "Pinned text"),
        )
        model = FakeModel()
        result = AnswerQuestion(
            search=searching(a, b),
            model=model,
            reranker=FakeReranker(("2",)),
            pinned=(pinned,),
        ).answer("q")
        assert [s.text for s in model.calls[0][1]] == ["Pinned text", "B text"]
        assert result.sources == (pinned, b)

    def test_a_pin_the_search_found_too_reads_once(self) -> None:
        a, b = make_chunk("a", "A text"), make_chunk("b", "B text")
        result = AnswerQuestion(
            search=searching(a, b), model=FakeModel(), pinned=(b,)
        ).answer("q")
        assert result.sources == (b, a)

    def test_a_pin_reads_when_the_search_finds_nothing(self) -> None:
        pinned = make_chunk("pinned", "Pinned text")
        result = AnswerQuestion(
            search=searching(), model=FakeModel(), pinned=(pinned,)
        ).answer("q")
        assert result.covered
        assert result.sources == (pinned,)

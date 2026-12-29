"""Test an answer shown as the model writes it."""

from pathlib import Path

import pytest

from ish.application.answer import (
    Answer,
    AnswerBlock,
    AnswerPart,
    AnswerRow,
    AnswerTerm,
)
from ish.domain.chunk import Chunk
from ish.interfaces.format import answer_text
from ish.interfaces.plain import plain
from ish.interfaces.stream import CHANGED, StreamedAnswer

A = Chunk(Path("/d/spec/a.adoc"), "", "section", "asciidoc", "Overview > Reset", 1, 9)
B = Chunk(Path("/d/spec/b.adoc"), "", "section", "asciidoc", "Registers", 3, 4)
QUESTION = "how does it reset"


def link(chunk: Chunk) -> str:
    return f"file://{chunk.path}#L{chunk.start_line}"


def _answer(*blocks: AnswerBlock, covered: bool = True, searches=()) -> Answer:
    parts = tuple(p for b in blocks for p in b.parts)
    return Answer(
        parts=parts,
        covered=covered,
        sources=(A, B),
        blocks=blocks,
        terms=(AnswerTerm("CTRL", "Control register", (B,)),),
        searches=searches,
    )


SUMMARY = AnswerBlock("summary", parts=(AnswerPart("It resets at boot.", (A,)),))
STEPS = AnswerBlock("steps", heading="How", parts=(AnswerPart("Write CTRL.", (B, A)),))
TABLE = AnswerBlock(
    "table",
    heading="Values",
    columns=("Register", "Reset"),
    rows=(AnswerRow(("CTRL", "0x0"), (B,)),),
)
GAPS = AnswerBlock("gaps", parts=(AnswerPart("No source names the delay."),))


class Screen:
    def __init__(self) -> None:
        self.text = ""

    def __call__(self, text: str) -> None:
        self.text += text


@pytest.mark.parametrize("footnotes", [True, False])
@pytest.mark.parametrize("streamed", [0, 1, 2, 4])
def test_what_streams_and_the_rest_are_the_whole_answer(footnotes, streamed) -> None:
    """A terminal shows the text the whole answer is, however much streamed."""
    answer = _answer(SUMMARY, STEPS, TABLE, GAPS)
    screen = Screen()
    stream = StreamedAnswer(QUESTION, link, write=screen, footnotes=footnotes)
    for block in answer.blocks[:streamed]:
        stream.block(block)
    rest = stream.rest(answer, kind_of=lambda c: "doc")
    whole, _ = answer_text(
        answer, QUESTION, link, kind_of=lambda c: "doc", footnotes=footnotes
    )
    assert screen.text + rest == whole


PARTS = AnswerBlock(
    "table",
    parts=(AnswerPart("All of the team."),),
    columns=("Part", "Chunks"),
    rows=(AnswerRow(("`docs`", "80")),),
    own=True,
)


@pytest.mark.parametrize("rest", [(), (SUMMARY,), (SUMMARY, STEPS)])
def test_the_table_of_ish_streams_first_and_the_answer_goes_on(rest) -> None:
    """The table shows at once, and what the model adds is no other answer."""
    answer = _answer(PARTS, *rest)
    screen = Screen()
    stream = StreamedAnswer(QUESTION, link, write=screen)
    stream.block(PARTS)
    assert "| `docs` | 80     |" in screen.text
    ending = stream.rest(answer)
    assert CHANGED not in ending
    assert screen.text + ending == answer_text(answer, QUESTION, link)[0]


def test_an_answer_that_does_not_start_with_what_streamed_comes_whole() -> None:
    screen = Screen()
    stream = StreamedAnswer(QUESTION, link, write=screen)
    stream.block(STEPS)
    answer = _answer(SUMMARY, STEPS, searches=("reset delay",))
    rest = stream.rest(answer)
    assert rest == f"{CHANGED}\n\n{answer_text(answer, QUESTION, link)[0]}"


def test_an_answer_not_covered_after_a_stream_comes_whole() -> None:
    screen = Screen()
    stream = StreamedAnswer(QUESTION, link, write=screen)
    stream.block(SUMMARY)
    answer = _answer(covered=False)
    assert stream.rest(answer).startswith(f"{CHANGED}\n\n# {QUESTION}")


def test_each_piece_is_drawn_when_a_renderer_is_given() -> None:
    screen = Screen()
    stream = StreamedAnswer(
        QUESTION, link, write=screen, render=lambda text: f"<{text.strip()}>"
    )
    stream.block(SUMMARY)
    assert (
        screen.text
        == "<# how does it reset>\n<**Short answer:** It resets at boot. [^1]>\n"
    )


class TestLinks:
    """A citation of a streamed block opens its source before the sources show."""

    def test_each_source_numbered_so_far_has_its_link(self) -> None:
        stream = StreamedAnswer(QUESTION, link, write=Screen())
        assert stream.links() == {}
        stream.block(SUMMARY)
        assert stream.links() == {1: link(A)}
        stream.block(STEPS)
        assert stream.links() == {1: link(A), 2: link(B)}

    def test_the_whole_answer_numbers_the_links_after_its_end(self) -> None:
        stream = StreamedAnswer(QUESTION, link, write=Screen())
        stream.rest(_answer(STEPS))
        assert stream.links() == {1: link(B), 2: link(A)}

    def test_a_source_with_no_link_has_none(self) -> None:
        stream = StreamedAnswer(QUESTION, lambda chunk: "", write=Screen())
        stream.block(SUMMARY)
        assert stream.links() == {}


def test_a_streamed_answer_holds_no_control_character() -> None:
    """A model repeats what a source holds, an escape sequence too."""
    part = AnswerPart("It\x1b[2J resets.\x9b", (A,))
    streamed = AnswerBlock("summary", parts=(part,))
    screen = Screen()
    stream = StreamedAnswer(
        "how\x07?", lambda chunk: f"{link(chunk)}\x1b[2J\n", write=screen
    )
    stream.block(streamed)
    shown = screen.text + stream.rest(_answer(streamed, STEPS))
    assert "It[2J resets." in shown
    assert plain(shown) == shown
    assert all(url.isprintable() for url in stream.links().values())


def test_an_answer_written_whole_holds_no_control_character() -> None:
    rest = StreamedAnswer(QUESTION, link, write=Screen()).rest(
        _answer(AnswerBlock("summary", parts=(AnswerPart("a\x1b[2Jb", (A,)),)))
    )
    assert "a[2Jb" in rest
    assert plain(rest) == rest


@pytest.mark.parametrize("streamed", [0, 1, 2])
def test_the_credits_end_the_sources_once_and_stand_above_the_searches(
    streamed,
) -> None:
    credits = {A.path: "Example Wiki", B.path: "The team"}
    answer = _answer(SUMMARY, STEPS, searches=("reset delay",))
    screen = Screen()
    stream = StreamedAnswer(QUESTION, link, write=screen, credit_of=credits.get)
    for block in answer.blocks[:streamed]:
        stream.block(block)
    text = screen.text + stream.rest(answer)
    assert "/d/spec/\n\nCredit: Example Wiki\n\nCredit: The team\n\n## Follow" in text
    assert text == answer_text(answer, QUESTION, link, credit_of=credits.get)[0]


def test_a_window_that_lists_the_sources_apart_gets_no_credit_in_the_text() -> None:
    answer = _answer(SUMMARY)
    given = {"sources": False, "credit_of": lambda path: "Example Wiki"}
    stream = StreamedAnswer(QUESTION, link, write=Screen(), **given)
    assert "Credit" not in stream.rest(answer)
    assert "Credit" not in answer_text(answer, QUESTION, link, **given)[0]

"""Test the output shapes."""

from pathlib import Path

import pytest

from ish.application.files import Files
from ish.application.filters import Filters
from ish.application.grep import Grepped, Line
from ish.domain.chunk import Chunk
from ish.domain.text import fenced_lines
from ish.interfaces.format import (
    EXCERPT_CHARS,
    EXCERPT_LINES,
    Citation,
    cell_width,
    citations,
    credit_lines,
    cut_left,
    display_path,
    format_chunk_line,
    format_grep_line,
    format_result_line,
    format_selection,
    grep_reply,
    listing_lines,
    mark_citations,
    narrowed_by,
    preview_title,
    render,
    result_summaries,
    source_list,
    summary_of,
    symbol_of,
    with_credits,
)
from tests.unit.interfaces.owner_words import OWNER_WORDS


class TestCutLeft:
    """A path is cut from the left, so its file and line stay in view."""

    def test_a_wide_character_takes_two_cells(self) -> None:
        assert cell_width("文件.py") == 7
        assert cut_left("目录/文件.py", 9) == "…/文件.py"
        assert cut_left("目录/文件.py", 8) == "…文件.py"

    def test_a_combining_mark_takes_no_cell(self) -> None:
        assert cell_width("e\u0301") == 1

    @pytest.mark.parametrize(
        ("text", "width", "shown"),
        [
            ("a/b.py:1", 10, "a/b.py:1"),
            ("one/two/three/deep_module.py:1", 20, "…/deep_module.py:1"),
            ("a_long_file_name.py", 8, "…name.py"),
            ("abc", 1, "…"),
            ("abc", 0, ""),
        ],
    )
    def test_the_end_of_the_text_stays(self, text: str, width: int, shown: str) -> None:
        assert cut_left(text, width) == shown


def chunk(symbol: str | None = "run") -> Chunk:
    return Chunk(
        path=Path("/proj/src/a.py"),
        text="pass",
        kind="function",
        language="python",
        symbol=symbol,
        start_line=12,
        end_line=27,
    )


class TestGrepShape:
    """Verify the shape an editor picker parses.

    A picker splits on colons to find the file and the line it should
    open and preview, so those must come first and nothing before them
    may contain a colon.
    """

    def test_file_and_line_lead(self) -> None:
        line = format_grep_line(chunk())
        assert line.split(":")[1] == "12"

    def test_a_column_is_present(self) -> None:
        """An editor expects file:line:column even when column is one."""
        assert format_grep_line(chunk()).split(":")[2] == "1"

    def test_the_symbol_follows(self) -> None:
        assert format_grep_line(chunk()).endswith("function  run")

    def test_a_score_is_included_when_given(self) -> None:
        assert "[0.75]" in format_grep_line(chunk(), 0.75)

    def test_no_score_when_none(self) -> None:
        assert "[" not in format_grep_line(chunk())

    def test_an_unnamed_chunk_still_renders(self) -> None:
        assert "<anonymous>" in format_grep_line(chunk(None))


class TestPlainShape:
    """Verify the shape a person reads."""

    def test_line_range_is_shown(self) -> None:
        assert "12-27" in format_chunk_line(chunk())

    def test_a_result_leads_with_its_score(self) -> None:
        assert format_result_line(chunk(), 0.9).startswith("[0.90]")

    def test_symbol_of_names_the_unnamed(self) -> None:
        assert symbol_of(chunk(None)) == "<anonymous>"


def text_chunk(text: str, path: Path = Path("/proj/src/a.py")) -> Chunk:
    return Chunk(
        path=path,
        text=text,
        kind="section",
        language="markdown",
        symbol="Watchdog",
        start_line=3,
        end_line=9,
    )


class TestTextShape:
    """Verify the text shape shows what a chunk says, not only where it is.

    An agent that reads only a heading writes a guess as a fact. The text
    shape puts the start of each chunk under its line, and marks a cut,
    so that a reader never takes a part for the whole.
    """

    def test_the_excerpt_follows_the_result_line(self) -> None:
        out = render(text_chunk("The gain is 4.\nIt applies after HDR."), "text", 0.5)
        lines = out.splitlines()
        assert lines[0].startswith("[0.50] ")
        assert lines[1:] == ["    The gain is 4.", "    It applies after HDR."]

    def test_a_listing_takes_the_text_shape_too(self) -> None:
        out = render(text_chunk("One line."), "text")
        assert out.splitlines() == [
            format_chunk_line(text_chunk("One line.")),
            "    One line.",
        ]

    def test_a_long_chunk_is_cut_and_marked(self) -> None:
        text = "\n".join(f"line {n}" for n in range(EXCERPT_LINES + 5))
        lines = render(text_chunk(text), "text", 0.5).splitlines()
        assert lines[EXCERPT_LINES] == f"    line {EXCERPT_LINES - 1}"
        assert lines[-1] == "    (more text follows)"
        assert len(lines) == EXCERPT_LINES + 2

    def test_a_long_line_is_cut_and_marked(self) -> None:
        lines = render(text_chunk("x" * (EXCERPT_CHARS + 50)), "text").splitlines()
        assert lines[1] == "    " + "x" * EXCERPT_CHARS
        assert lines[2] == "    (more text follows)"

    def test_the_characters_stop_the_excerpt_between_lines(self) -> None:
        text = "\n".join(["a" * EXCERPT_CHARS, "b", "c"])
        lines = render(text_chunk(text), "text").splitlines()
        assert lines[1:] == ["    " + "a" * EXCERPT_CHARS, "    (more text follows)"]

    def test_a_short_chunk_is_not_marked(self) -> None:
        assert "more text" not in render(text_chunk("Short."), "text", 0.5)

    def test_an_unreadable_chunk_says_so(self, tmp_path: Path) -> None:
        out = render(text_chunk("", tmp_path / "gone.md"), "text", 0.5)
        assert out.splitlines()[1] == "    (The text of this chunk cannot be read.)"

    def test_a_chunk_with_no_text_says_so(self, tmp_path: Path) -> None:
        empty = tmp_path / "blank.md"
        empty.write_text("\n" * 12)
        out = render(text_chunk("", empty), "text", 0.5)
        assert out.splitlines()[1] == "    (This chunk holds no text.)"

    def test_the_text_is_read_from_the_file_when_the_index_holds_none(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "spec.md"
        source.write_text("".join(f"row {n}\n" for n in range(1, 12)))
        out = render(text_chunk("", source), "text", 0.5)
        assert out.splitlines()[1:] == [f"    row {n}" for n in range(3, 10)]


class TestTheTextGiven:
    """The text shape shows the text the index parsed, and the part that matched."""

    def test_the_given_text_replaces_the_file(self) -> None:
        out = render(
            text_chunk("include::regs.adoc[]"), "text", 0.5, text="|REG_A |0x1"
        )
        assert out.splitlines()[1:] == ["    |REG_A |0x1"]

    def test_a_matched_part_says_so(self) -> None:
        out = render(text_chunk("x"), "text", 0.5, text="The part.", matched=True)
        assert out.splitlines()[1:] == [
            "    (the part of this chunk that matched best; the chunk holds more)",
            "    The part.",
        ]


class TestTheBase:
    """Verify a path is written from the directory a caller asked about.

    A server shared by several callers has a working directory that
    means nothing to them. An editor resolves a result against the
    directory it asked about, so the path is written from there.
    """

    def test_a_path_under_the_base_is_relative_to_it(self) -> None:
        assert display_path(Path("/proj/src/a.py"), Path("/proj")) == Path("src/a.py")

    def test_a_path_outside_the_base_stays_absolute(self) -> None:
        shown = display_path(Path("/proj/src/a.py"), Path("/other"))
        assert shown == Path("/proj/src/a.py")

    def test_without_a_base_the_working_directory_is_used(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        monkeypatch.chdir(tmp_path)
        assert display_path(tmp_path / "src" / "a.py") == Path("src/a.py")
        assert display_path(Path("/proj/src/a.py")) == Path("/proj/src/a.py")

    def test_every_shape_takes_the_base(self) -> None:
        base = Path("/proj")
        assert render(chunk(), "plain", 0.5, base=base).startswith("[0.50] src/a.py:")
        assert render(chunk(), "plain", base=base).startswith("src/a.py:")
        assert render(chunk(), "grep", 0.5, base=base).startswith("src/a.py:12:1:")


class TestFormatAnswer:
    """An answer prints as Markdown, so it reads in a terminal and in an editor."""

    @staticmethod
    def _chunk(name: str, line: int = 1):
        from ish.domain.chunk import Chunk

        return Chunk(
            Path(f"/d/{name}.adoc"), "t", "section", "asciidoc", name, line, line + 4
        )

    @staticmethod
    def _link(chunk) -> str:
        return f"https://docs.example.com/{chunk.path.name}#{chunk.location.fragment()}"

    def test_each_source_is_numbered_once_in_order_of_first_citation(self) -> None:
        from ish.application.answer import Answer, AnswerPart
        from ish.interfaces.format import format_answer

        a, b = self._chunk("a"), self._chunk("b", 10)
        answer = Answer(
            parts=(
                AnswerPart("B says so", (b,)),
                AnswerPart(", and A agrees", (a, b)),
                AnswerPart("."),
            ),
            covered=True,
            sources=(a, b),
        )
        assert format_answer(answer, "Who  agrees?\n", self._link, Path("/d")) == (
            "# Who agrees?\n"
            "\n"
            "B says so [^1], and A agrees [^2] [^1].\n"
            "\n"
            "## Sources\n"
            "\n"
            "[^1]: [b.adoc:10-14](https://docs.example.com/b.adoc#L10-14)\n"
            "    b\n"
            "    ./\n"
            "[^2]: [a.adoc:1-5](https://docs.example.com/a.adoc#L1-5)\n"
            "    a\n"
            "    ./"
        )

    def test_not_covered_lists_the_closest_sources(self) -> None:
        from ish.application.answer import Answer
        from ish.interfaces.format import NOT_COVERED_TEXT, format_answer

        a = self._chunk("a")
        answer = Answer(parts=(), covered=False, sources=(a,))
        assert format_answer(answer, "MTBF?", self._link, Path("/d")) == (
            f"# MTBF?\n\n> {NOT_COVERED_TEXT}\n\n## Closest sources\n\n"
            "1. [a.adoc:1-5](https://docs.example.com/a.adoc#L1-5)\n"
            "   a\n"
            "   ./"
        )

    def test_paragraphs_wrap_at_80_and_a_marker_stays_on_its_word(self) -> None:
        from ish.application.answer import Answer, AnswerPart
        from ish.interfaces.format import WIDTH, format_answer

        a = self._chunk("a")
        long = "word " * 40 + "end"
        answer = Answer(
            parts=(AnswerPart(long + "\n\n", (a,)), AnswerPart("Second.", (a,))),
            covered=True,
            sources=(a,),
        )
        out = format_answer(answer, "q", self._link, Path("/d"))
        body = out.split("## Sources")[0].strip().split("\n")[2:]
        assert all(len(line) <= WIDTH for line in body)
        assert body[-3].endswith("end [^1]")
        assert body[-2:] == ["", "Second. [^1]"]

    def test_a_long_heading_wraps_under_its_source(self) -> None:
        from ish.application.answer import Answer, AnswerPart
        from ish.domain.chunk import Chunk
        from ish.interfaces.format import WIDTH, format_answer

        heading = " > ".join(["Overview of the function"] * 6)
        chunk = Chunk(Path("/d/a.adoc"), "t", "section", "asciidoc", heading, 1, 2)
        answer = Answer(
            parts=(AnswerPart("x", (chunk,)),), covered=True, sources=(chunk,)
        )
        out = format_answer(answer, "q", self._link, Path("/d"))
        below = out.split("## Sources\n\n")[1].split("\n")[1:-1]
        assert len(below) > 1
        assert all(line.startswith("   ") and len(line) <= WIDTH for line in below)


class TestPartsAreSpaced:
    """Claude returned sentences as parts with no space between them."""

    @staticmethod
    def _answer(*texts: str):
        from ish.application.answer import Answer, AnswerPart

        return Answer(
            parts=tuple(AnswerPart(t) for t in texts), covered=True, sources=()
        )

    @pytest.mark.parametrize(
        ("texts", "joined"),
        [
            (("It stops.", "Then it resets."), "It stops. Then it resets."),
            (("It stops ", "and resets."), "It stops and resets."),
            (("It stops", ", then resets", "."), "It stops, then resets."),
            (("A", "", "B"), "A B"),
        ],
    )
    def test_parts_join_with_one_space(self, texts, joined) -> None:
        from ish.interfaces.format import number_citations

        assert number_citations(self._answer(*texts))[0] == joined


class TestParagraphs:
    """A part that ends a paragraph ends in newlines, after its markers."""

    def test_markers_stay_before_the_paragraph_break(self) -> None:
        from ish.application.answer import Answer, AnswerPart
        from ish.domain.chunk import Chunk
        from ish.interfaces.format import number_citations

        a = Chunk(Path("/d/a.adoc"), "t", "section", "asciidoc", "a", 1, 2)
        b = Chunk(Path("/d/b.adoc"), "t", "section", "asciidoc", "b", 3, 4)
        answer = Answer(
            parts=(
                AnswerPart("It resets.\n\n", (a,)),
                AnswerPart("It is refused in test mode.", (b,)),
            ),
            covered=True,
            sources=(a, b),
        )
        assert number_citations(answer)[0] == (
            "It resets.[1]\n\nIt is refused in test mode.[2]"
        )


class TestFollowUpSearchesAreShown:
    def test_the_searches_follow_the_sources(self) -> None:
        from ish.application.answer import Answer, AnswerPart
        from ish.domain.chunk import Chunk
        from ish.interfaces.format import format_answer

        a = Chunk(Path("/d/a.adoc"), "t", "section", "asciidoc", "a", 1, 2)
        answer = Answer(
            parts=(AnswerPart("x", (a,)),),
            covered=True,
            sources=(a,),
            searches=("the handler", "the register"),
        )
        out = format_answer(answer, "q", lambda c: "file:///d/a.adoc#L1-2", Path("/d"))
        assert out.endswith("## Follow-up searches\n\n- the handler\n- the register")


class TestLayout:
    """A structured answer reads from the top down, as a person reads it."""

    @staticmethod
    def _chunk(name: str, line: int = 1):
        from ish.domain.chunk import Chunk

        return Chunk(
            Path(f"/d/spec/{name}.adoc"),
            "t",
            "section",
            "asciidoc",
            f"{name} head",
            line,
            line + 4,
        )

    def _answer(self):
        from ish.application.answer import Answer, AnswerBlock, AnswerPart, AnswerRow

        a, b, c = self._chunk("a"), self._chunk("b", 10), self._chunk("c", 20)
        blocks = (
            AnswerBlock("summary", parts=(AnswerPart("It is 49 ms.", (a,)),)),
            AnswerBlock(
                "table",
                heading="Registers",
                columns=("Name", "Bits"),
                rows=(
                    AnswerRow(("ERR_MODE_TIMER", "25:24"), (b,)),
                    AnswerRow(("A|B", "1"), (a, b)),
                ),
            ),
            AnswerBlock(
                "steps",
                heading="How",
                parts=(
                    AnswerPart("Write 0x01 to CTRL_CMD.", (c,)),
                    AnswerPart("Set CTRL_GO."),
                ),
            ),
            AnswerBlock("prose", heading="Why", parts=(AnswerPart("Because.", (b,)),)),
            AnswerBlock("gaps", parts=(AnswerPart("CLK_IN is open.", (c,)),)),
        )
        return Answer(parts=(), covered=True, sources=(a, b, c), blocks=blocks)

    def _out(self) -> str:
        from ish.interfaces.format import format_answer

        return format_answer(
            self._answer(),
            "q",
            lambda ch: f"file://{ch.path}",
            Path("/d"),
            kind_of=lambda ch: "doc",
        )

    def test_the_short_answer_comes_first(self) -> None:
        assert self._out().split("\n")[2] == "**Short answer:** It is 49 ms. [^1]"

    def test_a_table_lines_up_escapes_pipes_and_cites_each_row(self) -> None:
        out = self._out()
        table = out.split("### Registers\n\n")[1].split("\n\n")[0].split("\n")
        assert table == [
            "| Name           | Bits  | Sources   |",
            "|----------------|-------|-----------|",
            "| ERR_MODE_TIMER | 25:24 | [^2]      |",
            "| A\\|B           | 1     | [^1] [^2] |",
        ]

    def test_steps_are_numbered(self) -> None:
        steps = self._out().split("### How\n\n")[1].split("\n\n")[0]
        assert steps == "1. Write 0x01 to CTRL_CMD. [^3]\n2. Set CTRL_GO."

    def test_what_is_open_is_gathered_in_one_block(self) -> None:
        out = self._out()
        assert "> **Not in the documents**\n>\n> - CLK_IN is open. [^3]" in out

    def test_a_long_gap_wraps_inside_the_quote(self) -> None:
        from ish.application.answer import Answer, AnswerBlock, AnswerPart
        from ish.interfaces.format import WIDTH, format_answer

        gap = AnswerBlock("gaps", parts=(AnswerPart("word " * 40),))
        answer = Answer(parts=(), covered=True, sources=(), blocks=(gap,))
        out = format_answer(answer, "q", lambda ch: "")
        quoted = [line for line in out.split("\n") if line.startswith(">")]
        assert quoted[2].startswith("> - ")
        assert all(line.startswith(">   ") for line in quoted[3:])
        assert all(len(line) <= WIDTH for line in quoted)

    def test_sources_name_the_file_then_the_type_heading_and_directory(self) -> None:
        sources = self._out().split("## Sources\n\n")[1].split("\n")
        assert sources[:3] == [
            "[^1]: [a.adoc:1-5](file:///d/spec/a.adoc)",
            "    doc · a head",
            "    spec/",
        ]
        assert len(sources) == 9

    def test_the_data_numbers_citations_as_the_text_does(self) -> None:
        from ish.interfaces.format import layout_data

        data, cited = layout_data(self._answer())
        assert [b["kind"] for b in data] == [
            "summary",
            "table",
            "steps",
            "prose",
            "gaps",
        ]
        assert data[0]["text"] == "It is 49 ms.[1]"
        assert data[1]["rows"][1] == {"cells": ["A|B", "1"], "cites": "[1][2]"}
        assert data[2]["items"] == ["Write 0x01 to CTRL_CMD.[3]", "Set CTRL_GO."]
        assert data[4]["items"] == ["CLK_IN is open.[3]"]
        assert [c.path.name for c in cited] == ["a.adoc", "b.adoc", "c.adoc"]

    def test_an_answer_with_no_layout_is_one_prose_block(self) -> None:
        from ish.application.answer import Answer, AnswerPart
        from ish.interfaces.format import layout_data

        a = self._chunk("a")
        data, _ = layout_data(
            Answer(parts=(AnswerPart("Flat.", (a,)),), covered=True, sources=(a,))
        )
        assert data == [{"kind": "prose", "heading": "", "text": "Flat.[1]"}]

    def test_a_table_with_a_note_prints_it_above(self) -> None:
        from ish.application.answer import Answer, AnswerBlock, AnswerPart, AnswerRow
        from ish.interfaces.format import format_answer

        table = AnswerBlock(
            "table",
            parts=(AnswerPart("Values at 40 fps."),),
            columns=("Q",),
            rows=(AnswerRow(("49 ms",)),),
        )
        out = format_answer(
            Answer(parts=(), covered=True, sources=(), blocks=(table,)), "q", str
        )
        assert "Values at 40 fps.\n\n| Q     | Sources |" in out


def test_a_long_follow_up_search_wraps_under_its_dash() -> None:
    from ish.application.answer import Answer
    from ish.interfaces.format import format_answer

    answer = Answer(
        parts=(), covered=True, sources=(), searches=("word " * 30, "short")
    )
    tail = format_answer(answer, "q", str).split("## Follow-up searches\n\n")[1]
    lines = tail.split("\n")
    assert lines[0].startswith("- word")
    assert lines[1].startswith("  word")
    assert [line for line in lines if line.startswith("- ")] == [lines[0], "- short"]


class TestFootnotes:
    """Markers link to their sources in Markdown, and stay plain in JSON."""

    def test_each_marker_has_a_definition_in_the_sources(self) -> None:
        import re

        out = TestLayout()._out()
        used = set(re.findall(r"\[\^(\d+)\](?!:)", out))
        defined = set(re.findall(r"^\[\^(\d+)\]:", out, re.M))
        assert used == defined == {"1", "2", "3"}

    def test_a_definition_continues_on_indented_lines(self) -> None:
        sources = TestLayout()._out().split("## Sources\n\n")[1].split("\n")
        assert all(line.startswith(("[^", "    ")) for line in sources if line)

    def test_closest_sources_cite_nothing_so_they_are_a_list(self) -> None:
        from ish.application.answer import Answer
        from ish.domain.chunk import Chunk
        from ish.interfaces.format import format_answer

        a = Chunk(Path("/d/a.adoc"), "t", "section", "asciidoc", "a", 1, 2)
        out = format_answer(Answer(parts=(), covered=False, sources=(a,)), "q", str)
        assert "\n1. [a.adoc:1-2]" in out
        assert "[^" not in out

    def test_plain_markers_for_json_and_plain_text(self) -> None:
        from ish.interfaces.format import bracket, footnote

        assert (bracket(3), footnote(3)) == ("[3]", " [^3]")


def test_footnote_markers_stand_apart_from_words_and_each_other() -> None:
    import re

    out = TestLayout()._out()
    body = out.split("## Sources")[0]
    assert not re.search(r"\S\[\^\d+\]", body.replace("| [^", "|  [^"))


def test_a_wrapped_heading_path_never_starts_a_quote() -> None:
    from ish.application.answer import Answer, AnswerPart
    from ish.domain.chunk import Chunk
    from ish.interfaces.format import format_answer

    heading = " > ".join(["Overview", "Function Description", "Operating State"] * 4)
    chunk = Chunk(Path("/d/a.adoc"), "t", "section", "asciidoc", heading, 1, 2)
    answer = Answer(parts=(AnswerPart("x", (chunk,)),), covered=True, sources=(chunk,))
    sources = format_answer(answer, "q", str).split("## Sources")[1].split("\n")
    assert len([line for line in sources if line.startswith("    ")]) > 2
    assert not any(line.lstrip().startswith(">") for line in sources)
    assert "Overview › Function Description" in "\n".join(sources)


class TestFormatBrief:
    """A brief answer is the short answer alone, with no citations."""

    @staticmethod
    def _chunk():
        from ish.domain.chunk import Chunk

        return Chunk(Path("/d/a.adoc"), "t", "section", "asciidoc", "a", 1, 2)

    def test_the_summary_alone_with_no_markers(self) -> None:
        from ish.application.answer import Answer, AnswerBlock, AnswerPart
        from ish.interfaces.format import format_brief

        a = self._chunk()
        answer = Answer(
            parts=(),
            covered=True,
            sources=(a,),
            blocks=(
                AnswerBlock("summary", parts=(AnswerPart("It is 49 ms.", (a,)),)),
                AnswerBlock(
                    "prose", heading="More", parts=(AnswerPart("Detail.", (a,)),)
                ),
            ),
        )
        assert format_brief(answer) == "It is 49 ms."

    def test_an_answer_with_no_layout_is_its_text(self) -> None:
        from ish.application.answer import Answer, AnswerPart
        from ish.interfaces.format import format_brief

        a = self._chunk()
        answer = Answer(
            parts=(AnswerPart("First.", (a,)), AnswerPart("Second.")),
            covered=True,
            sources=(a,),
        )
        assert format_brief(answer) == "First. Second."

    def test_a_long_answer_wraps(self) -> None:
        from ish.application.answer import Answer, AnswerBlock, AnswerPart
        from ish.interfaces.format import WIDTH, format_brief

        long = AnswerBlock("summary", parts=(AnswerPart("word " * 40),))
        out = format_brief(Answer(parts=(), covered=True, sources=(), blocks=(long,)))
        assert all(len(line) <= WIDTH for line in out.split("\n"))
        assert "\n" in out

    def test_not_covered_is_one_line(self) -> None:
        from ish.application.answer import Answer
        from ish.interfaces.format import format_brief

        answer = Answer(parts=(), covered=False, sources=(self._chunk(),))
        assert format_brief(answer) == "The documents do not answer this."


USAGE = {
    "model": "claude-sonnet-5-5",
    "input_tokens": 24422,
    "output_tokens": 1642,
    "rerank_model": "claude-haiku-5-5",
    "rerank_input_tokens": 9448,
    "rerank_output_tokens": 60,
    "turns": 1,
    "searches": [],
    "timings": {"searching": 0.92, "reading": 19.81, "choosing": 5.1, "writing": 8.8},
    "seconds": 34.6,
}


class TestFormatUsage:
    """A table says where the seconds and tokens of an answer went."""

    def test_a_local_answer(self) -> None:
        from ish.interfaces.format import format_usage

        assert format_usage(USAGE, versions="ish 0.9.3") == "\n".join(
            [
                "stage     time  model                  in    out",
                "search   0.9 s",
                "read    19.8 s",
                "rerank   5.1 s  claude-haiku-5-5    9,448     60",
                "answer   8.8 s  claude-sonnet-5-5  24,422  1,642",
                "total   34.6 s",
                "",
                "ish 0.9.3",
            ]
        )

    def test_the_total_names_the_cost_claude_reports(self) -> None:
        from ish.interfaces.format import format_usage

        lines = format_usage({**USAGE, "cost_usd": 0.01234}).splitlines()
        assert lines[-1].split() == ["total", "34.6", "s", "about", "$0.0123"]

    def test_a_stage_with_a_model_and_no_time_shows_its_tokens(self) -> None:
        from ish.interfaces.format import format_usage

        untimed = {k: v for k, v in USAGE.items() if k not in ("timings", "seconds")}
        assert format_usage(untimed).splitlines() == [
            "stage   time  model                  in    out",
            "rerank        claude-haiku-5-5    9,448     60",
            "answer        claude-sonnet-5-5  24,422  1,642",
        ]

    def test_follow_up_searches_and_turns_are_counted(self) -> None:
        from ish.interfaces.format import format_usage

        usage = {
            **USAGE,
            "rerank_model": "",
            "turns": 3,
            "searches": ["a", "b"],
            "timings": {"writing": 12.0, "following": 1.5},
        }
        assert format_usage(usage).splitlines() == [
            "stage        time  model                           in    out",
            "answer     12.0 s  claude-sonnet-5-5, 3 turns  24,422  1,642",
            "follow-up   1.5 s  2 searches",
            "total      34.6 s",
        ]

    def test_a_value_that_is_not_a_number_reads_as_nothing(self) -> None:
        from ish.interfaces.format import format_usage

        usage = {"model": "m", "input_tokens": "many", "timings": {"writing": "x"}}
        assert format_usage(usage).splitlines() == [
            "stage    time  model  in  out",
            "answer  0.0 s  m       0    0",
        ]

    def test_a_search_with_no_model_has_no_model_column(self) -> None:
        from ish.interfaces.format import format_usage

        usage = {"timings": {"searching": 0.5}, "seconds": 0.5}
        assert format_usage(usage).splitlines() == [
            "stage    time",
            "search  0.5 s",
            "total   0.5 s",
        ]

    def test_the_usage_of_an_answer_carries_every_key(self) -> None:
        from ish.application.answer import Answer
        from ish.interfaces.format import answer_usage, format_usage

        answer = Answer(
            parts=(),
            covered=True,
            sources=(),
            model="m",
            input_tokens=10,
            output_tokens=2,
            turns=1,
            timings=(("searching", 0.5), ("writing", 2.0)),
            seconds=2.75,
        )
        usage = answer_usage(answer)
        assert usage["timings"] == {"searching": 0.5, "writing": 2.0}
        assert format_usage(usage).splitlines()[-1] == "total   2.8 s"


class TestTermsSection:
    """The acronyms of an answer come before its sources, each with a citation."""

    def _answer(self):
        from ish.application.answer import Answer, AnswerPart, AnswerTerm

        a, b = (
            chunk("a"),
            Chunk(Path("/r/b.adoc"), "t", "section", "asciidoc", "B", 1, 2),
        )
        return (
            Answer(
                parts=(AnswerPart("AE runs.", (a,)),),
                covered=True,
                sources=(a, b),
                terms=(
                    AnswerTerm("AE", "Auto Exposure", (a,)),
                    AnswerTerm("EV", "Exposure Value", (b,)),
                ),
            ),
            a,
            b,
        )

    def test_terms_sit_between_the_answer_and_the_sources(self) -> None:
        from ish.interfaces.format import format_answer

        answer, _a, _b = self._answer()
        text = format_answer(answer, "q", lambda c: "file:///x")
        assert text.index("## Terms") < text.index("## Sources")
        assert "- **AE**: Auto Exposure [^1]" in text
        # A source only a term cites is numbered after the answer's own.
        assert "- **EV**: Exposure Value [^2]" in text
        assert "[^2]: [b.adoc" in text

    def test_the_data_numbers_a_new_source_after_the_cited(self) -> None:
        from ish.interfaces.format import terms_data

        answer, a, b = self._answer()
        data, cited = terms_data(answer, [a])
        assert data == [
            {"term": "AE", "meaning": "Auto Exposure", "cites": [1]},
            {"term": "EV", "meaning": "Exposure Value", "cites": [2]},
        ]
        assert cited == [a, b]

    def test_an_answer_without_terms_has_no_section(self) -> None:
        from dataclasses import replace

        from ish.interfaces.format import format_answer

        answer, _a, _b = self._answer()
        text = format_answer(replace(answer, terms=()), "q", lambda c: "file:///x")
        assert "## Terms" not in text


class TestFormatChat:
    """A chat reply is short and cited, or the full answer."""

    @staticmethod
    def _answer(*parts, sources=(), blocks=(), covered=True):
        from ish.application.answer import Answer

        return Answer(parts=parts, covered=covered, sources=sources, blocks=blocks)

    def test_a_brief_reply_keeps_its_markers_and_names_each_source(self) -> None:
        from ish.application.answer import AnswerBlock, AnswerPart
        from ish.interfaces.format import format_chat

        a = Chunk(Path("spec/a.adoc"), "t", "section", "asciidoc", "a", 10, 20)
        b = Chunk(Path("spec/b.adoc"), "t", "section", "asciidoc", "b", 3, 4)
        answer = self._answer(
            sources=(a, b),
            blocks=(
                AnswerBlock(
                    "summary",
                    parts=(
                        AnswerPart("It is 49 ms", (a,)),
                        AnswerPart(" in mode B.", (b,)),
                    ),
                ),
                AnswerBlock(
                    "prose", heading="More", parts=(AnswerPart("Detail.", (a,)),)
                ),
            ),
        )
        link = lambda c: f"file:///{c.path}"  # noqa: E731
        assert format_chat(answer, "why", link, brief=True) == (
            "It is 49 ms [1] in mode B. [2]\n\n"
            "1. [spec/a.adoc:10-20](file:///spec/a.adoc)\n"
            "2. [spec/b.adoc:3-4](file:///spec/b.adoc)",
            [a, b],
        )

    def test_a_brief_reply_with_no_summary_uses_its_parts(self) -> None:
        from ish.application.answer import AnswerPart
        from ish.interfaces.format import format_chat

        a = Chunk(Path("spec/a.adoc"), "t", "section", "asciidoc", "a", 1, 2)
        answer = self._answer(AnswerPart("Yes.", (a,)), sources=(a,))
        assert format_chat(answer, "why", lambda c: "u", brief=True) == (
            "Yes. [1]\n\n1. [spec/a.adoc:1-2](u)",
            [a],
        )

    def test_a_brief_reply_that_cites_nothing_is_its_text(self) -> None:
        from ish.application.answer import AnswerPart
        from ish.interfaces.format import format_chat

        answer = self._answer(AnswerPart("Yes."))
        assert format_chat(answer, "why", lambda c: "", brief=True) == ("Yes.", [])

    def test_an_uncovered_question_says_so_in_one_line(self) -> None:
        from ish.interfaces.format import format_chat

        answer = self._answer(covered=False)
        reply = format_chat(answer, "why", lambda c: "", brief=True)
        assert reply == ("The documents do not answer this.", [])
        assert format_chat(answer, "why", lambda c: "", brief=False) == reply

    def test_a_full_reply_is_the_answer_with_plain_markers(self) -> None:
        from ish.application.answer import Answer, AnswerPart, AnswerTerm
        from ish.interfaces.format import answer_text, format_chat

        a = chunk()
        answer = Answer(
            parts=(AnswerPart("Long.", (a,)),),
            covered=True,
            sources=(a,),
            terms=(AnswerTerm("AE", "Auto Exposure", (a,)),),
        )
        link = lambda c: "file:///x"  # noqa: E731
        text, cited = format_chat(answer, "why", link, brief=False)
        assert (text, cited) == answer_text(answer, "why", link, footnotes=False)
        assert "[^" not in text
        assert "Long. [1]" in text
        assert "- **AE**: Auto Exposure [1]" in text
        place = f"{a.path.name}{a.location.render()}"
        assert f"## Sources\n\n1. [{place}](file:///x)\n   " in text


class TestCheckedClaims:
    """A reader tells a fact from an inference, and sees what failed the check."""

    @staticmethod
    def _chunk() -> Chunk:
        return Chunk(Path("/d/a.adoc"), "t", "section", "asciidoc", "a", 3, 9)

    def _answer(self, *, covered: bool = True):
        from ish.application.answer import (
            UNCONFIRMED,
            Answer,
            AnswerBlock,
            AnswerPart,
            AnswerRow,
        )

        a = self._chunk()
        stated = AnswerPart("DMA sets the window.", (a,), "stated", "", ((a, "sets"),))
        implied = AnswerPart("The host can invert it.", (a,), "implied")
        failed = AnswerPart(
            "DMA reads a queue.", (a,), UNCONFIRMED, "the quoted words do not state it"
        )
        return Answer(
            parts=(stated, implied) if covered else (),
            covered=covered,
            sources=(a,),
            blocks=(
                AnswerBlock("prose", parts=(stated, implied)),
                AnswerBlock("steps", parts=(implied,)),
                AnswerBlock(
                    "table",
                    columns=("R",),
                    rows=(AnswerRow(("WDT_EN",), (a,), "implied", ((a, "sets"),)),),
                ),
            )
            if covered
            else (),
            unconfirmed=(failed,),
        )

    def test_an_inference_is_marked_where_it_stands(self) -> None:
        from ish.interfaces.format import format_answer

        text = format_answer(self._answer(), "q", lambda c: "x")
        assert (
            "DMA sets the window. [^1] Inference: The host can invert it. [^1]" in text
        )
        assert "1. Inference: The host can invert it. [^1]" in text
        assert "| WDT_EN | [^1] (inference) |" in text

    def test_the_unconfirmed_claims_stand_apart_with_their_reasons(self) -> None:
        from ish.interfaces.format import UNCONFIRMED_HEADING, format_answer

        text = format_answer(self._answer(), "q", lambda c: "x")
        assert f"> **{UNCONFIRMED_HEADING}**" in text
        assert (
            "> - DMA reads a queue. (the quoted words do not state it.) "
            "Cites a.adoc:3-9." in text
        )
        assert text.index("Unconfirmed") < text.index("## Sources")

    def test_an_answer_with_no_claim_left_still_shows_what_failed(self) -> None:
        from ish.interfaces.format import format_answer, format_chat

        text = format_answer(self._answer(covered=False), "q", lambda c: "x")
        assert "DMA reads a queue." in text
        assert "## Closest sources" in text
        chat, cited = format_chat(
            self._answer(covered=False), "q", lambda c: "x", brief=True
        )
        assert chat.startswith("The documents do not answer this.\n\n> **Unconfirmed")
        assert cited == []

    def test_a_chat_with_nothing_unconfirmed_says_one_line(self) -> None:
        from dataclasses import replace

        from ish.interfaces.format import format_chat

        answer = replace(self._answer(covered=False), unconfirmed=())
        chat, _ = format_chat(answer, "q", lambda c: "x", brief=True)
        assert chat == "The documents do not answer this."

    def test_the_data_marks_an_inferred_row_and_step(self) -> None:
        from ish.interfaces.format import layout_data

        data, _ = layout_data(self._answer())
        assert data[1]["items"] == ["Inference: The host can invert it.[1]"]
        assert data[2]["rows"][0]["basis"] == "implied"
        assert data[2]["rows"][0]["cites"] == "[1] (inference)"

    def test_each_cited_chunk_lists_the_words_it_gave(self) -> None:
        from ish.interfaces.format import quotes_by_chunk

        assert quotes_by_chunk(self._answer()) == {self._chunk(): ["sets"]}

    def test_the_usage_names_the_check(self) -> None:
        from dataclasses import replace

        from ish.interfaces.format import answer_usage, format_usage

        answer = replace(
            self._answer(),
            check_model="judge",
            check_input_tokens=1200,
            check_output_tokens=40,
            claims_checked=6,
            timings=(("checking", 1.5),),
        )
        table = format_usage(answer_usage(answer))
        assert "check  1.5 s  judge, 6 claims, 1 unconfirmed  1,200   40" in table

    def test_the_usage_names_the_rounds_of_reading(self) -> None:
        from dataclasses import replace

        from ish.interfaces.format import answer_usage, format_usage

        answer = replace(self._answer(), model="m", turns=2, reads=7)
        assert "m, 2 turns, 7 rounds of reading" in format_usage(answer_usage(answer))


class TestATreeOnAServer:
    """Verify a file of a tree on a server reads as its tree name and path.

    Its root on this machine is an empty directory, so a path from it
    would tell a reader nothing, and its text comes from the server.
    """

    ROOT = Path("/data/ish/trees/specs")

    @pytest.fixture()
    def files(self):
        from ish.application.files import Files
        from tests.unit.application.fake_source import FakeSource

        return Files({self.ROOT: FakeSource({"docs/a.adoc": b"= A\n\nWatchdog.\n"})})

    def tree_chunk(self) -> Chunk:
        return Chunk(self.ROOT / "docs/a.adoc", "", "section", "asciidoc", "A", 1, 3)

    def test_every_line_names_the_tree(self, files) -> None:
        from ish.interfaces.format import format_selection

        found = self.tree_chunk()
        assert display_path(found.path, Path("/proj"), files) == Path(
            "specs/docs/a.adoc"
        )
        assert format_chunk_line(found, files=files).startswith("specs/docs/a.adoc:1-3")
        assert format_selection(found, files) == "specs/docs/a.adoc:1"
        assert render(found, "grep", 0.5, files=files).startswith(
            "specs/docs/a.adoc:1:1:"
        )

    def test_an_excerpt_reads_the_server(self, files) -> None:
        shown = render(self.tree_chunk(), "text", 0.5, files=files)
        assert "    Watchdog." in shown

    def test_an_answer_names_the_tree_and_a_source_with_no_link(self, files) -> None:
        from ish.application.answer import Answer, AnswerPart
        from ish.interfaces.format import format_answer, format_chat

        found = self.tree_chunk()
        answer = Answer(
            parts=(AnswerPart("Yes.", (found,)),), covered=True, sources=(found,)
        )
        whole = format_answer(answer, "q", lambda c: "", files=files)
        assert "[^1]: a.adoc:1-3\n" in whole
        assert whole.endswith("\n    specs/docs/")
        brief, _ = format_chat(answer, "q", lambda c: "", brief=True, files=files)
        assert brief.endswith("1. specs/docs/a.adoc:1-3")


class TestListingLines:
    def test_a_source_at_a_revision_names_it_after_where_it_is(self) -> None:
        source = {
            "name": "hw",
            "chunks": 7,
            "server": "svn",
            "where": "svn://x/hw",
            "revision": "48211",
            "labels": ["a", "b"],
        }
        assert listing_lines([source]) == ["hw  7  svn svn://x/hw@48211  a,b"]

    def test_a_source_with_no_labels_ends_at_where_it_is(self) -> None:
        source = {"name": "hw", "chunks": 0, "server": "git", "labels": None}
        assert listing_lines([source]) == ["hw  0  git"]

    def test_no_entry_gives_no_line(self) -> None:
        assert listing_lines([]) == []


class TestAnswerWithoutItsSources:
    """A window lists the sources beside the reply, so the text need not."""

    def test_the_text_leaves_the_list_out_and_returns_the_sources(self) -> None:
        from ish.application.answer import Answer, AnswerPart
        from ish.domain.chunk import Chunk
        from ish.interfaces.format import answer_text, format_chat

        cited = Chunk(Path("/t/a.md"), "x", "section", "markdown", "Reset", 1, 3)
        answer = Answer(
            parts=(AnswerPart("It resets.", (cited,)),),
            covered=True,
            sources=(cited,),
        )
        text, sources = answer_text(
            answer, "why?", lambda c: "", footnotes=False, sources=False
        )
        assert sources == [cited]
        assert "## Sources" not in text and "a.md" not in text
        assert "## Sources" in answer_text(answer, "why?", lambda c: "")[0]
        brief, cited_brief = format_chat(
            answer, "why?", lambda c: "", brief=True, sources=False
        )
        assert cited_brief == [cited] and "a.md" not in brief
        full, _ = format_chat(answer, "why?", lambda c: "", brief=False, sources=False)
        assert "## Sources" not in full

    def test_a_question_not_covered_lists_no_closest_sources(self) -> None:
        from ish.application.answer import Answer
        from ish.domain.chunk import Chunk
        from ish.interfaces.format import answer_text

        near = Chunk(Path("/t/b.md"), "x", "section", "markdown", "Near", 1, 3)
        answer = Answer(parts=(), covered=False, sources=(near,))
        text, sources = answer_text(answer, "why?", lambda c: "", sources=False)
        assert sources == [near]
        assert "Closest sources" not in text


class TestAnswerFooter:
    """One line under a compact answer stands for the table of its usage."""

    def test_it_names_the_time_the_model_the_reads_and_the_cost(self) -> None:
        from ish.application.answer import Answer
        from ish.interfaces.format import answer_footer

        chunk = Chunk(Path("/r/a.md"), "", "section", "markdown", "A", 1, 2)
        answer = Answer(
            parts=(),
            covered=True,
            sources=(chunk, chunk),
            model="sonnet",
            seconds=12.94,
            cost_usd=0.0364,
        )
        assert answer_footer(answer) == "12.9 s · sonnet · read 2 chunks · $0.036"

    def test_a_cost_that_rounds_to_zero_shows_as_below_a_tenth_of_a_cent(self) -> None:
        from ish.application.answer import Answer
        from ish.interfaces.format import answer_footer

        chunk = Chunk(Path("/r/a.md"), "", "section", "markdown", "A", 1, 2)
        answer = Answer(
            parts=(), covered=True, sources=(chunk,), seconds=0.5, cost_usd=0.0004
        )
        assert answer_footer(answer) == "0.5 s · read 1 chunk · < $0.001"

    def test_it_leaves_out_what_the_answer_does_not_name(self) -> None:
        from ish.application.answer import Answer
        from ish.interfaces.format import answer_footer

        chunk = Chunk(Path("/r/a.md"), "", "section", "markdown", "A", 1, 2)
        answer = Answer(parts=(), covered=True, sources=(chunk,), seconds=0.5)
        assert answer_footer(answer) == "0.5 s · read 1 chunk"


class TestSummary:
    """A list of results shows one line that says what each chunk holds."""

    @staticmethod
    def of(language: str, text: str | None) -> str:
        chunk = Chunk(Path("/t/a"), "", "function", language, "f", 1, 9)
        return summary_of(chunk, text)

    def test_a_docstring_says_what_a_function_does(self) -> None:
        text = 'def fuse(a, b):\n    """Merge two ranked lists."""\n    return a\n'
        assert self.of("python", text) == "Merge two ranked lists."

    def test_a_docstring_after_a_signature_of_several_lines(self) -> None:
        text = (
            "def fuse(\n    rankings: list[tuple[int, float]], limit: int\n"
            ') -> list[int]:\n    """Merge two ranked lists."""\n'
        )
        assert self.of("python", text) == "Merge two ranked lists."

    def test_a_docstring_that_opens_alone_gives_its_next_line(self) -> None:
        text = 'class A:\n    """\n    Hold the parts.\n\n    More.\n    """\n'
        assert self.of("python", text) == "Hold the parts."

    def test_a_docstring_with_a_prefix(self) -> None:
        assert self.of("python", 'def f():\n    r"""Raw doc."""\n') == "Raw doc."
        assert self.of("python", "class A:\n    '''Doc.'''\n") == "Doc."

    def test_a_decorator_belongs_to_its_definition(self) -> None:
        text = '@app.route(\'/x\')\ndef f():\n    """Serve x."""\n'
        assert self.of("python", text) == "Serve x."

    def test_a_module_docstring_is_its_first_line(self) -> None:
        text = '"""Rank chunks for a query."""\n\nimport re\n'
        assert self.of("python", text) == "Rank chunks for a query."

    def test_a_shebang_and_a_coding_cookie_say_nothing(self) -> None:
        text = '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""Tool to rank."""\n'
        assert self.of("python", text) == "Tool to rank."

    def test_a_license_and_a_copyright_say_nothing(self) -> None:
        text = (
            "/* SPDX-License-Identifier: GPL-2.0 */\n"
            "/* Copyright (c) 2020 Foo */\nint main(void) {}\n"
        )
        assert self.of("cpp", text) == "int main(void) {}"
        assert self.of("systemverilog", "// Copyright\nmodule top;\n") == (
            "module top;"
        )

    def test_a_comment_in_the_body_is_no_summary(self) -> None:
        text = "def f():\n    x = 1  # noqa\n    # TODO: fix this\n    return x\n"
        assert self.of("python", text) == "def f():"

    def test_a_string_in_the_body_is_no_docstring(self) -> None:
        text = "def f():\n    q = '''\n    SELECT * FROM t\n    '''\n"
        assert self.of("python", text) == "def f():"

    def test_a_block_comment_of_c_gives_its_text(self) -> None:
        text = "/**\n * Start the timer.\n */\nvoid start(void) {}\n"
        assert self.of("cpp", text) == "Start the timer."

    def test_a_banner_of_marks_says_nothing(self) -> None:
        text = "/***********\n *\n * Start the timer.\n ****/\nvoid f(){}\n"
        assert self.of("cpp", text) == "Start the timer."
        assert self.of("cpp", "/*\n *\n * Stop it.\n */\nvoid f(){}\n") == "Stop it."

    def test_a_brief_tag_is_dropped(self) -> None:
        assert self.of("cpp", "/** @brief Start the timer. */\nvoid f(){}\n") == (
            "Start the timer."
        )

    def test_a_line_comment_after_the_head_gives_its_text(self) -> None:
        text = "int f(void) {\n    // Count the ticks.\n    return 0;\n}\n"
        assert self.of("cpp", text) == "Count the ticks."

    def test_a_directive_of_c_is_no_comment(self) -> None:
        text = "#include <x.h>\n#define FOO 1 // the foo\n"
        assert self.of("cpp", text) == "#include <x.h>"

    def test_an_empty_comment_block_gives_the_head_line(self) -> None:
        text = "module top;\n/*\n*/\nendmodule\n"
        assert self.of("systemverilog", text) == "module top;"

    def test_comments_that_say_nothing_give_nothing(self) -> None:
        assert self.of("python", "# Copyright 2024\n#!\n") == ""

    def test_a_section_gives_its_first_prose_line(self) -> None:
        text = "## Ranking\n\n- The gate, measured over 20 queries:\n"
        assert self.of("markdown", text) == "The gate, measured over 20 queries:"

    def test_a_fenced_block_is_no_prose(self) -> None:
        text = "## Use\n\n```bash\nrm -rf /\n```\nThe text.\n"
        assert self.of("markdown", text) == "The text."

    def test_a_table_an_html_comment_and_an_image_are_no_prose(self) -> None:
        assert self.of("markdown", "## Use\n| a | b |\n|---|---|\n") == ""
        text = "## Use\n<!-- hidden -->\n![img](x.png)\nText\n"
        assert self.of("markdown", text) == "Text"

    def test_a_quote_mark_is_dropped(self) -> None:
        assert self.of("markdown", "## Use\n> Note: quote\n") == "Note: quote"

    def test_a_rule_is_no_prose(self) -> None:
        assert self.of("markdown", "# Notes\n***\n_ _ _\nThe text.\n") == "The text."

    def test_a_markdown_rule_opens_no_block(self) -> None:
        assert self.of("markdown", "# Notes\n----\nThe text.\n") == "The text."

    def test_an_asciidoc_block_is_no_prose(self) -> None:
        text = "== Timers\n[source,c]\n----\nint x;\n----\n1. Set the period.\n"
        assert self.of("asciidoc", text) == "Set the period."

    def test_an_asciidoc_table_is_no_prose(self) -> None:
        text = "== Regs\n.Registers\n[cols=2]\n|===\n|Name |Reset\n|CTRL |0x0\n|===\n"
        assert self.of("asciidoc", text) == ""

    def test_an_include_is_no_prose(self) -> None:
        assert self.of("asciidoc", "== Regs\ninclude::regs.adoc[]\n") == ""

    def test_an_admonition_label_is_dropped(self) -> None:
        assert self.of("asciidoc", "== Regs\nNOTE: The register.\n") == (
            "The register."
        )

    def test_a_section_of_headings_alone_gives_nothing(self) -> None:
        assert self.of("markdown", "# One\n## Two\n") == ""

    def test_another_language_gives_its_first_line_with_a_word(self) -> None:
        assert self.of("yaml", "\n  name: watchdog\n  period: 4\n") == (
            "name: watchdog"
        )
        assert self.of("json", '{\n  "name": "watchdog"\n}\n') == '"name": "watchdog"'
        assert self.of("json", "{\n") == ""

    def test_control_characters_are_dropped(self) -> None:
        assert self.of("yaml", "\x00\x01bin\tary\x02\ufeff") == "bin ary"

    def test_no_text_gives_nothing(self) -> None:
        assert self.of("python", None) == ""
        assert self.of("python", "") == ""
        assert self.of("python", "\n   \n") == ""

    def test_the_marks_of_asciidoc_are_prose_in_markdown(self) -> None:
        assert self.of("markdown", "## Use\n[link](x) starts it.\n") == (
            "[link](x) starts it."
        )
        assert self.of("markdown", "## Use\n:smile: emoji\n") == ":smile: emoji"
        assert self.of("markdown", "## Use\n.hidden files\n") == ".hidden files"
        assert self.of("asciidoc", "== Use\n:toc:\n[[anchor]]\n.Title\nText.\n") == (
            "Text."
        )

    def test_a_description_of_asciidoc_gives_its_text(self) -> None:
        assert self.of("asciidoc", "== Regs\nterm:: definition text\n") == (
            "definition text"
        )
        assert self.of("asciidoc", "== Regs\nCTRL::\n  The control register.\n") == (
            "The control register."
        )

    def test_a_setext_heading_is_no_summary(self) -> None:
        assert self.of("markdown", "Setup\n=====\nThe body.\n") == "The body."
        assert self.of("markdown", "Setup\n-----\nThe body.\n") == "The body."
        # A rule after a blank line ends a paragraph, and heads nothing.
        assert self.of("markdown", "The body.\n\n-----\n") == "The body."

    def test_a_bracket_in_a_string_opens_nothing(self) -> None:
        text = 'def f(a=\'(\'):\n    """Open paren in default."""\n'
        assert self.of("python", text) == "Open paren in default."

    def test_an_f_string_and_bytes_are_no_docstring(self) -> None:
        assert self.of("python", "def f():\n    f'''Not {x}.'''\n") == "def f():"
        assert self.of("python", 'def f():\n    b"""Not doc."""\n') == "def f():"
        assert self.of("python", 'def f():\n    u"""Doc."""\n') == "Doc."

    def test_a_comment_in_a_conditional_block_is_no_summary(self) -> None:
        text = "#if 0\n// dead\n#endif\nvoid f(){}\n"
        assert self.of("cpp", text) == "void f(){}"
        assert self.of("cpp", "#if 0 // dead\nvoid f(){}\n") == "void f(){}"
        text = "`ifdef SIM\n// only in simulation\n`endif\nmodule top;\n"
        assert self.of("systemverilog", text) == "module top;"

    def test_a_comment_after_a_closed_block_is_a_summary(self) -> None:
        text = "#ifndef X_H\n#define X_H\n#endif\n/** Start it. */\nvoid f(){}\n"
        assert self.of("cpp", text) == "Start it."

    def test_format_characters_are_dropped(self) -> None:
        assert self.of("yaml", "x = '‮ evil​'\n") == "x = ' evil'"
        assert self.of("yaml", "﻿name: x\n") == "name: x"

    def test_a_long_line_is_cut(self) -> None:
        line = "word " * 40
        summary = self.of("yaml", line)
        assert len(summary) == 120
        assert summary.endswith("…")
        assert line.startswith(summary[:-1])


class TestResultSummaries:
    """The summary of a result reads a file of the disk, once, and no server."""

    def test_the_head_of_each_chunk_is_read_from_its_file(self, tmp_path: Path) -> None:
        path = tmp_path / "a.py"
        path.write_text(
            'def one():\n    """First."""\n\n\ndef two():\n    """Second."""\n'
        )
        chunks = [
            Chunk(path, "", "function", "python", "two", 5, 6),
            Chunk(path, "", "function", "python", "one", 1, 2),
        ]
        assert result_summaries(chunks) == ["Second.", "First."]

    def test_a_text_given_or_carried_needs_no_read(self, tmp_path: Path) -> None:
        gone = tmp_path / "gone.py"
        given = Chunk(gone, "", "function", "python", "f", 1, 2)
        carried = Chunk(gone, '"""Carried."""', "module", "python", "m", 1, 1)
        summaries = result_summaries([given, carried], texts=['"""Given."""', None])
        assert summaries == ["Given.", "Carried."]

    def test_a_file_that_cannot_be_read_gives_nothing(self, tmp_path: Path) -> None:
        chunk = Chunk(tmp_path / "gone.py", "", "function", "python", "f", 1, 2)
        assert result_summaries([chunk]) == [""]

    def test_a_chunk_of_a_slide_gives_nothing(self, tmp_path: Path) -> None:
        from ish.domain.location import SlideRange

        deck = tmp_path / "a.pptx"
        deck.write_bytes(b"PK")
        chunk = Chunk(deck, "", "slide", "pptx", "Intro", 1, 1, SlideRange(1, 1))
        assert result_summaries([chunk]) == [""]

    def test_each_head_is_read_and_summed_up_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A minified file gives every chunk the range (1, 1)."""
        from ish.interfaces import format as module

        path = tmp_path / "min.json"
        path.write_text('[{"name": "REG_0"}, ' * 5000 + "{}]")
        asked: list[list[tuple[int, int]]] = []
        read = module.read_heads

        def counted(target, heads, encodings=(), files=None):
            asked.append(list(heads))
            return read(target, heads, encodings, files)

        monkeypatch.setattr(module, "read_heads", counted)
        chunks = [Chunk(path, "", "entry", "json", f"R{n}", 1, 1) for n in range(50)]
        summaries = result_summaries(chunks)
        assert asked == [[(1, 1)]]
        assert summaries == [""] * 50

    def test_no_chunk_of_a_minified_file_gets_the_text_of_another(
        self, tmp_path: Path
    ) -> None:
        """The start of the one long line is the text of the first entry alone."""
        path = tmp_path / "min.json"
        path.write_text(
            '{"registers": ['
            + ", ".join(f'{{"name": "REG_{n}"}}' for n in range(2000))
            + "]}"
        )
        first = Chunk(path, "", "entry", "json", "REG_0", 1, 1)
        last = Chunk(path, "", "entry", "json", "REG_1999", 1, 1)
        # Neither shows the text of REG_0, so each row shows its kind.
        assert result_summaries([first, last]) == ["", ""]

    def test_a_file_of_a_tree_on_a_server_is_not_read(self, tmp_path: Path) -> None:
        from ish.application.files import Files
        from tests.unit.application.fake_source import FakeSource

        root = tmp_path / "specs"
        source = FakeSource({"a.py": b'"""Say what a does."""\n'})
        chunk = Chunk(root / "a.py", "", "module", "python", "a", 1, 1)
        assert result_summaries([chunk], Files({root: source})) == [""]
        assert source.reads == []


class TestCitations:
    """One rule tells a citation from a bracket, for every front end."""

    def test_a_bracket_after_a_word_is_no_citation(self) -> None:
        """A register index such as x[2] read as a citation of the answer."""
        assert citations("Reg x[2] and IR_A[1] set, and y[^3].") == []

    def test_a_citation_follows_a_space_or_starts_a_line(self) -> None:
        text = "It does [1] and [^2].\n[3] starts a line."
        assert [c.number for c in citations(text)] == [1, 2, 3]
        assert citations("A [12].") == [Citation(2, 6, 12)]

    def test_a_citation_in_a_code_span_is_code(self) -> None:
        assert [c.number for c in citations("`a [1]` and b [2]")] == [2]

    def test_the_text_of_a_link_is_no_citation(self) -> None:
        assert citations("See [1](https://e.invalid/x).") == []

    def test_marking_keeps_code_and_writes_each_citation(self) -> None:
        marked = mark_citations("x [1] `[2]` y[3] [^4]", lambda n: f"<{n}>")
        assert marked == "x <1> `[2]` y[3] <4>"

    @pytest.mark.parametrize("span", ["`a`", "`ab`", "``a``", "``a`b``"])
    def test_a_citation_between_two_spans_is_cited(self, span: str) -> None:
        """A span of one character ran on to the next span, over the citation."""
        text = f"Set {span} [1] and {span} [2]."
        assert [c.number for c in citations(text)] == [1, 2]

    @pytest.mark.parametrize("span", ["`a [2]`", "``a [2]``", "```a [2]```"])
    def test_a_bracket_in_a_span_of_any_run_is_code(self, span: str) -> None:
        """A span of two backticks read as two empty spans, so [2] was cited."""
        assert [c.number for c in citations(f"{span} b [3]")] == [3]
        assert mark_citations(f"{span} b [3]", str) == f"{span} b 3"

    def test_a_bracket_in_a_fenced_block_is_code(self) -> None:
        text = "See [1].\n\n```python\nx = [2]\n\n[3]\n```\n[4]\n~~~\n [5]\n~~~"
        assert [c.number for c in citations(text)] == [1, 4]
        marked = mark_citations(text, lambda n: f"<{n}>")
        assert marked == text.replace("[1]", "<1>").replace("[4]", "<4>")

    def test_a_fence_with_text_after_it_closes_no_block(self) -> None:
        assert citations("```\nx = [2]\n``` [^1]") == []


class TestAFencedBlockKeepsItsLines:
    """Each layout of an answer kept the prose and joined the lines of code.

    A fenced block keeps its lines and its spaces in every layout, under
    the indent of a step or a quote.
    """

    CODE = "```c\nint x;\n\n  x = 1;\n```"

    @staticmethod
    def _markdown(*blocks) -> str:
        from ish.application.answer import Answer
        from ish.interfaces.format import format_answer

        a = Chunk(Path("/d/a.c"), "t", "function", "cpp", "a", 1, 2)
        answer = Answer(parts=(), covered=True, sources=(a,), blocks=blocks)
        return format_answer(answer, "q", lambda c: "", Path("/d"))

    def test_a_step_indents_its_block_under_its_number(self) -> None:
        from ish.application.answer import AnswerBlock, AnswerPart

        out = self._markdown(
            AnswerBlock("steps", parts=(AnswerPart(f"Declare it:\n{self.CODE}"),))
        )
        assert "1. Declare it:\n   ```c\n   int x;\n\n     x = 1;\n   ```\n" in out

    def test_a_gap_keeps_its_block_in_the_quote(self) -> None:
        from ish.application.answer import AnswerBlock, AnswerPart

        out = self._markdown(
            AnswerBlock("gaps", parts=(AnswerPart(f"{self.CODE}\nis not set."),))
        )
        quoted = "> - Code:\n>   ```c\n>   int x;\n>\n>     x = 1;\n>   ```\n"
        assert f"{quoted}>   is not set.\n" in out

    def test_a_long_paragraph_before_a_block_still_wraps(self) -> None:
        from ish.application.answer import AnswerBlock, AnswerPart

        words = " ".join(["word"] * 32)
        out = self._markdown(
            AnswerBlock("prose", parts=(AnswerPart(f"{words}\n{self.CODE}"),))
        )
        lines = out.split("\n")
        at = lines.index("```c")
        assert all(len(line) <= 80 for line in lines[:at])
        assert lines[at - 2 : at] == [" ".join(["word"] * 16)] * 2
        assert lines[at : at + 5] == self.CODE.split("\n")


class TestEveryJoinKeepsAFence:
    """A mark, a number, or a part next to code broke the block.

    A cited step or gap that ended in code wrote ``` [1]``, so its block
    never closed. A part, a short answer, or a step that opened with
    code put the fence after other text, so no block opened. Each join
    now puts the fence on a line of its own.
    """

    CODE = "```c\nint y = [2];\n```"

    @staticmethod
    def _markdown(*blocks) -> str:
        from ish.application.answer import Answer
        from ish.interfaces.format import format_answer

        answer = Answer(parts=(), covered=True, sources=(A,), blocks=blocks)
        return format_answer(answer, "q", lambda c: "", Path("/d"))

    @staticmethod
    def _closed(markdown: str) -> None:
        """Assert that markdown-it reads the code as one closed block."""
        from markdown_it import MarkdownIt

        found = [
            t for t in MarkdownIt("commonmark").parse(markdown) if t.type == "fence"
        ]
        assert [t.content for t in found] == ["int y = [2];\n"]

    @staticmethod
    def _cites_no_code(markdown: str) -> None:
        """Assert that the bracket of the code is no citation."""
        assert {c.number for c in citations(markdown)} == {1}

    def test_a_cited_step_that_ends_in_code_closes_it(self) -> None:
        from ish.application.answer import AnswerBlock, AnswerPart

        out = self._markdown(
            AnswerBlock("steps", parts=(AnswerPart(f"Set:\n{self.CODE}", (A,)),))
        )
        assert "1. Set:\n   ```c\n   int y = [2];\n   ```\n   [^1]\n" in out
        self._closed(out)
        self._cites_no_code(out)

    def test_a_step_that_opens_with_code_writes_its_marks_by_its_number(
        self,
    ) -> None:
        """A number alone on its line ended the list in markdown2."""
        from ish.application.answer import AnswerBlock, AnswerPart

        parts = (AnswerPart("First.", (A,)), AnswerPart(self.CODE, (A,)))
        out = self._markdown(AnswerBlock("steps", parts=parts))
        assert "1. First. [^1]\n2. [^1]\n   ```c\n   int y = [2];\n   ```\n" in out
        self._closed(out)
        self._cites_no_code(out)
        from markdown_it import MarkdownIt

        kinds = {"ordered_list_open", "list_item_open", "list_item_close", "fence"}
        tokens = [
            t.type for t in MarkdownIt("commonmark").parse(out) if t.type in kinds
        ]
        assert tokens == [
            "ordered_list_open",
            "list_item_open",
            "list_item_close",
            "list_item_open",
            "fence",
            "list_item_close",
        ]

    def test_a_step_that_opens_with_code_and_cites_nothing_leads_with_a_word(
        self,
    ) -> None:
        from ish.application.answer import AnswerBlock, AnswerPart
        from ish.interfaces.format import CODE_LEAD

        out = self._markdown(AnswerBlock("steps", parts=(AnswerPart(self.CODE),)))
        assert f"1. {CODE_LEAD}\n   ```c\n   int y = [2];\n   ```\n" in out
        self._closed(out)

    def test_a_cited_gap_that_ends_in_code_closes_it(self) -> None:
        from ish.application.answer import AnswerBlock, AnswerPart

        out = self._markdown(
            AnswerBlock("gaps", parts=(AnswerPart(f"Unset:\n{self.CODE}", (A,)),))
        )
        assert "> - Unset:\n>   ```c\n>   int y = [2];\n>   ```\n>   [^1]\n" in out
        self._closed(out)

    def test_a_gap_that_opens_with_code_writes_its_marks_by_its_bullet(
        self,
    ) -> None:
        """A bullet alone on its line lost the item in markdown2."""
        from ish.application.answer import AnswerBlock, AnswerPart

        out = self._markdown(AnswerBlock("gaps", parts=(AnswerPart(self.CODE, (A,)),)))
        assert "> - [^1]\n>   ```c\n>   int y = [2];\n>   ```\n" in out
        self._closed(out)

    def test_a_short_answer_that_opens_with_code_writes_its_label_above(
        self,
    ) -> None:
        from ish.application.answer import AnswerBlock, AnswerPart

        out = self._markdown(
            AnswerBlock("summary", parts=(AnswerPart(self.CODE, (A,)),))
        )
        assert "**Short answer:**\n```c\nint y = [2];\n```\n[^1]\n" in out
        self._closed(out)
        self._cites_no_code(out)

    def test_a_part_that_opens_with_code_starts_a_line(self) -> None:
        from ish.application.answer import AnswerBlock, AnswerPart

        parts = (
            AnswerPart("The code is:", (A,)),
            AnswerPart(self.CODE, (A,)),
            AnswerPart(" and it runs.", (A,)),
        )
        out = self._markdown(AnswerBlock("prose", parts=parts))
        assert (
            "The code is: [^1]\n```c\nint y = [2];\n```\n[^1] and it runs. [^1]\n"
            in out
        )
        self._closed(out)
        self._cites_no_code(out)

    def test_a_failed_claim_that_ends_in_code_closes_it(self) -> None:
        from ish.application.answer import UNCONFIRMED, Answer, AnswerPart
        from ish.interfaces.format import unconfirmed_lines

        failed = AnswerPart(f"Set:\n{self.CODE}", (A,), UNCONFIRMED, "no quote")
        answer = Answer(parts=(), covered=True, sources=(A,), unconfirmed=(failed,))
        lines = unconfirmed_lines(answer)
        assert lines[-3:] == [">   ```", ">   (no quote.) Cites a.c:1-2.", ""]


# The chunk the tests of a fence cite.
A = Chunk(Path("/d/a.c"), "t", "function", "cpp", "a", 1, 2)


class TestNoMarkOnAFence:
    """A mark on the line of a closing fence left the block open to the end."""

    @staticmethod
    def _text(*parts) -> str:
        from ish.application.answer import Answer
        from ish.interfaces.format import number_citations

        return number_citations(Answer(parts=parts, covered=True, sources=()))[0]

    def test_the_marks_of_a_part_that_ends_in_code_take_a_line(self) -> None:
        from ish.application.answer import AnswerPart

        a = Chunk(Path("/d/a.c"), "t", "function", "cpp", "a", 1, 2)
        text = self._text(AnswerPart("Do:\n```\nx = [2]\n```", (a,)), AnswerPart("."))
        assert text == "Do:\n```\nx = [2]\n```\n[1]."
        assert [c.number for c in citations(text)] == [1]

    def test_a_part_after_code_starts_a_line(self) -> None:
        from ish.application.answer import AnswerPart

        text = self._text(AnswerPart("```\nx\n```"), AnswerPart("Then run it."))
        assert text == "```\nx\n```\nThen run it."
        assert fenced_lines(text) == [True, True, True, False]

    def test_a_part_that_ends_a_line_takes_no_second_one(self) -> None:
        from ish.application.answer import AnswerPart

        text = self._text(AnswerPart("Run:\n"), AnswerPart("```\nx\n```"))
        assert text == "Run:\n```\nx\n```"
        assert fenced_lines(text) == [False, True, True, True]

    def test_an_inference_that_opens_with_code_marks_the_line_above(self) -> None:
        from ish.application.answer import AnswerPart

        text = self._text(AnswerPart(" ```\nx\n```", basis="implied"))
        assert text == "Inference:\n```\nx\n```"
        assert fenced_lines(text) == [False, True, True, True]


# A symbol, a file name, and a text that each hold an escape sequence.
HOSTILE = Chunk(
    path=Path("/proj/src/a\x1b[2J\nb.py"),
    text="one\x1b]0;title\x07\n\ttwo\x9b2J",
    kind="function",
    language="python\x1b[8m",
    symbol="run\x1b[2J\x9b1m\nnext",
    start_line=12,
    end_line=27,
)


class TestControlCharacters:
    """A name or a text of a file must not steer the terminal that shows it."""

    @pytest.mark.parametrize("shape", ["plain", "grep"])
    def test_a_result_is_one_line_of_text(self, shape: str) -> None:
        shown = render(HOSTILE, shape, score=0.5, base=Path("/proj"), terminal=True)
        assert shown.isprintable()
        assert "src/a[2J b.py:12" in shown
        assert shown.endswith("run[2J1m next")

    def test_an_excerpt_keeps_its_lines_and_no_control_character(self) -> None:
        shown = render(HOSTILE, "text", base=Path("/proj"), terminal=True)
        lines = shown.split("\n")
        assert [line.strip() for line in lines[1:]] == ["one]0;title", "two2J"]
        assert not any("\x1b" in line or "\x9b" in line for line in lines)

    @pytest.mark.parametrize("shape", ["plain", "grep", "text"])
    def test_a_program_gets_the_exact_path_and_text(self, shape: str) -> None:
        shown = render(HOSTILE, shape, score=0.5, base=Path("/proj"))
        assert str(HOSTILE.path.relative_to("/proj")) in shown
        assert HOSTILE.symbol in shown
        assert ("\x1b]0;title" in shown) == (shape == "text")

    def test_an_editor_gets_the_exact_place(self) -> None:
        assert format_selection(HOSTILE) == f"{HOSTILE.path}:12"

    def test_the_title_of_a_preview_is_text(self) -> None:
        shown = preview_title(HOSTILE, HOSTILE.path)
        assert shown == "/proj/src/a[2J b.py:12-27 · python[8m"

    def test_the_list_of_the_sources_of_an_answer_is_text(self) -> None:
        listed = source_list(
            True, [HOSTILE], lambda c: "https://example.com/\x1b[2J", lambda c: "d\x07"
        )
        (line,) = listed.lines
        assert (line.symbol, line.url, line.kind) == (
            "run[2J1m next",
            "https://example.com/[2J",
            "d",
        )
        assert line.path.isprintable()

    def test_a_listing_of_types_labels_and_sources_is_text(self) -> None:
        entries = [
            {"name": "d\x1b[2Joc", "chunks": 3, "server": "git\x9b", "labels": ["a\nb"]}
        ]
        assert listing_lines(entries) == ["d[2Joc  3  git  a b"]


class TestGrepReply:
    """The shape of grep, and a last line that says what was not read."""

    BASE = Path("/w")

    def _reply(self, *groups, credit_of=None, narrowed="", **found) -> list[str]:
        found = {"hits": len(groups), "read": 4} | found
        return grep_reply(
            Grepped(groups, **found),
            "PUMP",
            base=self.BASE,
            files=Files(),
            credit_of=credit_of,
            narrowed=narrowed,
        ).split("\n")

    def _line(self, number: int, text: str, hit: bool = True, name: str = "a.c"):
        return Line(self.BASE / "src" / name, number, text, hit)

    def test_a_line_reads_as_grep_writes_it(self) -> None:
        lines = self._reply((self._line(3, "PUMP = 1"),), (self._line(9, "PUMP"),))
        assert lines == [
            "src/a.c:3:PUMP = 1",
            "src/a.c:9:PUMP",
            "Lines shown: 2. Files that hold the text: 2. "
            "Files read: 4, each text file of the index and each grepable file.",
        ]

    def test_a_line_around_it_has_another_sign_and_groups_a_rule(self) -> None:
        lines = self._reply(
            (self._line(2, "", hit=False), self._line(3, "PUMP")),
            (self._line(8, "PUMP"),),
        )
        assert lines[:4] == ["src/a.c-2-", "src/a.c:3:PUMP", "--", "src/a.c:8:PUMP"]
        assert lines[4].startswith("Lines shown: 2. ")

    def test_a_credit_stands_above_the_totals(self) -> None:
        lines = self._reply(
            (self._line(3, "PUMP"),), credit_of=lambda path: f"From {path.name}"
        )
        assert lines[1] == "Credit: From a.c"
        assert lines[2].startswith("Lines shown: 1.")

    def test_no_file_holds_it_when_every_file_was_read(self) -> None:
        assert self._reply() == [
            "No file that ish reads holds 'PUMP'. "
            "Files read: 4, each text file of the index and each grepable file."
        ]

    @pytest.mark.parametrize(
        ("found", "said"),
        [
            ({"left": 7}, "Files left: 7, because ish starts no file after 20 seconds"),
            ({"unread": 3}, "Files that could not be read: 3."),
            ({"directories": 2}, "Directories that could not be listed: 2."),
            ({"unlisted": 1}, "no list of their files outside the index: 1."),
            ({"closed": 1}, "Trees whose index ish cannot read: 1."),
            ({"no_text": 1, "undecoded": 1}, "'encodings' option does not name"),
        ],
    )
    def test_what_was_not_read_is_no_proof(self, found: dict, said: str) -> None:
        (line,) = self._reply(**found)
        assert line.startswith("'PUMP' is not in the files that were read.")
        assert "No file that ish reads" not in line
        assert "each text file" not in line
        assert said in line

    def test_a_document_leaves_the_answer_whole(self) -> None:
        (line,) = self._reply(no_text=2)
        assert line.startswith("No file that ish reads holds 'PUMP'.")
        assert line.endswith("such as a PDF, which no grep reads: 2.")

    def test_lines_that_the_limit_left_out_are_named(self) -> None:
        line = self._reply((self._line(3, "PUMP"),), more=True)[-1]
        assert "More lines hold it than this reply shows." in line
        assert "at most 500" in line

    def test_a_higher_limit_is_advised_only_when_it_shows_more(self) -> None:
        most = tuple(self._line(number, "PUMP") for number in range(1, 501))
        for group, full in ((most, False), (most[:1], True)):
            line = self._reply(group, more=True, full=full)[-1]
            assert "Narrow the call with under or label." in line
            assert "higher limit" not in line

    def test_a_later_call_is_advised_only_when_it_can_read_further(self) -> None:
        """An agent sent the same call again and again to a server that hangs."""
        (line,) = self._reply(left=7, further=True)
        assert "A later call can read further" in line
        assert "Send the same call again" not in line
        (line,) = self._reply(left=7)
        assert "A later call" not in line
        assert "narrow it with under or label" in line

    def test_a_grep_that_read_nothing_proves_nothing(self) -> None:
        """A misspelled under gave "No file holds it"."""
        (line,) = self._reply(read=0, narrowed="under 'scr'")
        assert line == (
            "Nothing was read, because no file passes under 'scr'. This does not "
            "tell whether a file holds 'PUMP'. Files read: 0."
        )
        (line,) = self._reply(read=0)
        assert line.startswith("Nothing was read, because no file is there for a grep.")

    def test_a_narrowed_grep_speaks_of_its_part_alone(self) -> None:
        assert self._reply(narrowed="under 'src'") == [
            "No file that ish reads and that passes under 'src' holds 'PUMP'. "
            "Files read: 4, each text file of the index and each grepable file "
            "that passes under 'src'."
        ]

    def test_an_unknown_encoding_and_a_pdf_are_counted_apart(self) -> None:
        (line,) = self._reply(no_text=3, undecoded=1)
        assert "does not name, which no grep reads: 1." in line
        assert line.endswith("such as a PDF, which no grep reads: 2.")

    def test_a_filter_of_the_config_is_named_without_its_value(self) -> None:
        """A config above the served tree can name a path outside it."""
        given = Filters(label=("hwe",))
        used = Filters(under="private/", label=("hwe", "secret"))
        assert narrowed_by(given, used) == (
            "label 'hwe' and the 'under' option of the config "
            "and the 'label' option of the config"
        )
        both = Filters(under="src")
        assert narrowed_by(both, both) == "under 'src'"


class TestCreditLines:
    """One line for each different credit, however many texts ask for it."""

    def test_each_credit_shows_once_in_the_order_of_the_texts(self) -> None:
        credits = {"a": "Example Wiki", "b": "", "c": "The team", "d": "Example Wiki"}
        lines = credit_lines(
            [Path(name) for name in "abcda"], lambda path: credits[path.name]
        )
        assert lines == ["Credit: Example Wiki", "Credit: The team"]

    def test_no_function_and_no_credit_give_no_line(self) -> None:
        assert credit_lines([Path("a")], None) == []
        assert credit_lines([Path("a")], lambda path: "") == []

    def test_a_text_that_leaves_ish_holds_them_below_it(self) -> None:
        assert with_credits("x = 1\n", []) == "x = 1\n"
        assert with_credits("x = 1\n", ["Credit: A"]) == "x = 1\n\nCredit: A\n"

    def test_a_listing_with_no_credit_keeps_its_lines(self) -> None:
        entry = {"name": "wiki", "chunks": 3, "server": "git", "where": "https://x"}
        plain = listing_lines([entry | {"labels": ["hw"]}])
        assert plain == ["wiki  3  git https://x  hw"]
        credited = entry | {"labels": [], "credit": "Example Wiki"}
        first, second = listing_lines([entry | {"labels": ["hw"]}, credited])
        assert first == plain[0]
        assert second == "wiki  3  git https://x      Credit: Example Wiki"


class TestTheTableOfIsh:
    """The table that ish wrote of a whole tree shows in each form of an answer.

    A brief form shows the short answer alone, so it hid the table. The
    table rests on no source, so an empty column of sources is no part of it.
    """

    TABLE = (
        "All of the team.\n\n"
        "| Part       | What it holds | Chunks |\n"
        "|------------|---------------|--------|\n"
        "| `ish-wiki` | The pages.    | 1,200  |\n"
        "| `docs`     |               | 80     |"
    )

    @staticmethod
    def _answer(*said: str, summary: bool = False):
        from ish.application.answer import Answer, AnswerBlock, AnswerPart, AnswerRow

        a = Chunk(Path("spec/a.adoc"), "t", "section", "asciidoc", "a", 1, 2)
        table = AnswerBlock(
            "table",
            parts=(AnswerPart("All of the team."),),
            columns=("Part", "What it holds", "Chunks"),
            rows=(
                AnswerRow(("`ish-wiki`", "The pages.", "1,200")),
                AnswerRow(("`docs`", "", "80")),
            ),
            own=True,
        )
        parts = tuple(AnswerPart(text, (a,)) for text in said)
        kind = "summary" if summary else "prose"
        rest = (AnswerBlock(kind, parts=parts),) if parts else ()
        return Answer(parts, True, (a,), blocks=(table, *rest))

    def test_a_full_answer_opens_with_it(self) -> None:
        from ish.interfaces.format import format_answer

        out = format_answer(self._answer("It is a wiki."), "q", lambda c: "u")
        assert out.startswith(
            f"# q\n\n{self.TABLE}\n\nIt is a wiki. [^1]\n\n## Sources"
        )

    @pytest.mark.parametrize("written", OWNER_WORDS)
    def test_the_words_of_an_owner_mark_up_nothing(self, written: str) -> None:
        """The words are data, wherever a line of 80 columns breaks them."""
        from dataclasses import replace

        from ish.application.overview import Contents, Part, table
        from ish.domain.text import fences
        from ish.interfaces.format import (
            flat_text,
            format_answer,
            format_brief,
            format_chat,
        )

        answer = self._answer("It is a wiki.")
        for lead in range(81):
            words = f"{'x' * lead} {written} and so on"
            block = table(Contents(words, (Part("docs", 1, words),)))
            assert block is not None
            told = replace(answer, blocks=(block, *answer.blocks[1:]))
            for text, cited in (
                (format_answer(told, "q", lambda c: ""), 2),
                (format_chat(told, "q", lambda c: "", brief=True)[0], 1),
                (flat_text(told)[0], 0),
                (format_brief(told), 0),
            ):
                assert fences(text) == []
                assert len(citations(text)) == cited
                assert "](" not in text
                lines = text.split("\n")
                assert sum(line.startswith("|") for line in lines) == 3
                opened = [line for line in lines if line.startswith("[")]
                assert opened in ([], ["[^1]: a.adoc:1-2"])

    def test_a_table_alone_lists_no_sources(self) -> None:
        from ish.interfaces.format import format_answer

        assert format_answer(self._answer(), "q", str) == f"# q\n\n{self.TABLE}\n"

    @pytest.mark.parametrize("summary", [True, False])
    def test_a_brief_answer_keeps_it(self, summary: bool) -> None:
        from ish.interfaces.format import format_brief

        answer = self._answer("It is a wiki.", summary=summary)
        assert format_brief(answer) == f"{self.TABLE}\n\nIt is a wiki."
        assert format_brief(self._answer()) == self.TABLE

    @pytest.mark.parametrize("summary", [True, False])
    def test_a_brief_reply_of_a_chat_keeps_it(self, summary: bool) -> None:
        from ish.interfaces.format import format_chat

        answer = self._answer("It is a wiki.", summary=summary)
        text, cited = format_chat(answer, "q", lambda c: "u", brief=True)
        assert text == (f"{self.TABLE}\n\nIt is a wiki. [1]\n\n1. [spec/a.adoc:1-2](u)")
        assert cited == [answer.sources[0]]
        alone = format_chat(self._answer(), "q", lambda c: "u", brief=True)
        assert alone == (self.TABLE, [])

    def test_the_flat_text_of_an_answer_starts_with_it(self) -> None:
        from ish.interfaces.format import flat_text

        answer = self._answer("It is a wiki.")
        assert flat_text(answer) == (
            f"{self.TABLE}\n\nIt is a wiki.[1]",
            [answer.sources[0]],
        )
        assert flat_text(self._answer()) == (self.TABLE, [])

    def test_the_data_says_who_wrote_it(self) -> None:
        from ish.interfaces.format import layout_data

        data, cited = layout_data(self._answer("It is a wiki."))
        assert data[0] == {
            "kind": "table",
            "heading": "",
            "own": True,
            "text": "All of the team.",
            "columns": ["Part", "What it holds", "Chunks"],
            "rows": [
                {"cells": ["`ish-wiki`", "The pages.", "1,200"], "cites": ""},
                {"cells": ["`docs`", "", "80"], "cites": ""},
            ],
        }
        assert "own" not in data[1]
        assert data[1]["text"] == "It is a wiki.[1]"
        assert len(cited) == 1

"""Test the output shapes."""

from pathlib import Path

import pytest

from ish.domain.chunk import Chunk
from ish.interfaces import format
from ish.interfaces.format import (
    EXCERPT_CHARS,
    EXCERPT_LINES,
    cell_width,
    cut_left,
    display_path,
    format_chunk_line,
    format_grep_line,
    format_result_line,
    listing_lines,
    render,
    symbol_of,
)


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

    def test_it_leaves_out_what_the_answer_does_not_name(self) -> None:
        from ish.application.answer import Answer
        from ish.interfaces.format import answer_footer

        chunk = Chunk(Path("/r/a.md"), "", "section", "markdown", "A", 1, 2)
        answer = Answer(parts=(), covered=True, sources=(chunk,), seconds=0.5)
        assert answer_footer(answer) == "0.5 s · read 1 chunk"


class TestCutLeft:
    """A long path in a narrow place keeps its end, the part a reader looks for."""

    def test_a_text_that_fits_stays_whole(self) -> None:
        assert format.cut_left("~/src/fw", 8) == "~/src/fw"

    def test_a_long_path_keeps_its_last_names(self) -> None:
        cut = format.cut_left("/tmp/a-very-long-folder/firmware/core", 16)
        assert cut == "…/firmware/core"
        assert format.cells(cut) <= 16

    def test_a_name_with_no_folder_in_the_kept_part_is_cut_inside(self) -> None:
        assert format.cut_left("/a/core-subsystem-of-the-tree", 10) == "…-the-tree"

    @pytest.mark.parametrize(("width", "cut"), [(0, ""), (1, "…")])
    def test_no_room_leaves_the_ellipsis_alone(self, width: int, cut: str) -> None:
        assert format.cut_left("/a/b", width) == cut

    def test_a_wide_character_takes_two_cells(self) -> None:
        assert format.cells("日本") == 4
        assert format.cells("e\u0301") == 1
        assert format.cut_left("/x/日本語", 5) == "…本語"

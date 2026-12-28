"""Test how every front end lays out the results of a search."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ish import bootstrap
from ish.domain.chunk import Chunk
from ish.domain.location import SlideRange
from ish.domain.match import Match
from ish.interfaces.results import (
    MISC_ICON,
    NERD_ICONS,
    Group,
    LongLines,
    asks_about,
    first_line,
    group_by_file,
    hit_lines,
    kind_label,
    kind_overrides,
    lines_of,
    marks_of,
    query_words,
    tag_of,
    whole_marks,
)
from ish.settings import Settings


def code(start: int = 69, end: int = 84, path: str = "src/a.py") -> Chunk:
    return Chunk(Path(path), "", "function", "python", "f", start, end)


class TestTheTag:
    def test_a_kind_of_the_table_gets_its_tag(self) -> None:
        assert tag_of("async_method", "text", {}) == "mth"

    def test_another_kind_shows_its_first_three_letters(self) -> None:
        assert tag_of("variable", "text", {}) == "var"

    def test_the_nerd_style_gives_an_icon_or_the_misc_one(self) -> None:
        assert tag_of("class", "nerd", {}) == NERD_ICONS["class"]
        assert tag_of("variable", "nerd", {}) == MISC_ICON

    def test_an_override_wins_and_none_gives_nothing(self) -> None:
        assert tag_of("function", "nerd", {"function": "λ"}) == "λ"
        assert tag_of("function", "none", {"function": "λ"}) == ""

    def test_every_icon_is_a_codicon(self) -> None:
        """Nerd Fonts keep the codicons at 0xEA60 to 0xEC1E."""
        icons = [*NERD_ICONS.values(), MISC_ICON]
        assert all(0xEA60 <= ord(icon) <= 0xEC1E for icon in icons)


class TestOverrides:
    def test_entries_are_read(self) -> None:
        assert kind_overrides(["function=λ", " class = C "]) == (
            {"function": "λ", "class": "C"},
            [],
        )

    def test_a_wrong_entry_is_named(self) -> None:
        assert kind_overrides(["function", "=x", "class=", "enum=E"]) == (
            {"enum": "E"},
            ["function", "=x", "class="],
        )


class TestTheLabel:
    @pytest.mark.parametrize(
        ("kind", "label"),
        [
            ("function", "function"),
            ("async_function", "function"),
            ("async_method", "method"),
            ("section", "section"),
            ("type_alias", "type alias"),
        ],
    )
    def test_a_label_is_the_word_a_reader_uses(self, kind: str, label: str) -> None:
        assert kind_label(kind) == label


class TestWhereAChunkStarts:
    def test_a_chunk_of_lines(self) -> None:
        assert first_line(code()) == ":69"
        assert lines_of(code()) == "69-84"

    def test_a_chunk_with_a_place(self) -> None:
        slide = Chunk(
            Path("deck.pptx"), "", "slide", "pptx", "s", 1, 1, SlideRange(2, 2)
        )
        assert first_line(slide) == slide.location.render()
        assert lines_of(slide) == slide.location.render()


class TestGroupByFile:
    def test_a_file_shows_once_where_its_best_result_ranks(self) -> None:
        a1, b, a2 = code(1, 2, "a.py"), code(3, 4, "b.py"), code(5, 6, "a.py")
        results = [Match(a1, 0.9), Match(b, 0.8), Match(a2, 0.7)]
        assert group_by_file(results) == [
            Group(Path("a.py"), (0, 2)),
            Group(Path("b.py"), (1,)),
        ]

    def test_no_results_give_no_group(self) -> None:
        assert group_by_file([]) == []


class TestHits:
    def test_a_line_that_holds_a_word_of_the_query_is_a_hit(self) -> None:
        text = "def fuse_rankings(\n    scores = {}\n    for rank in ranks:\n"
        assert hit_lines(text, "fuse rank") == [1, 3]

    def test_case_does_not_count(self) -> None:
        assert hit_lines("Merge the Lists\n", "merge") == [1]

    def test_a_word_goes_on_after_a_combining_mark(self) -> None:
        text = "हिन्दी\nकाला\nदी ला\n"
        assert hit_lines(text, "दी") == [3]
        assert hit_lines(text, "ला") == [3]
        assert hit_lines(text, "हिन्दी") == [1]

    def test_a_filter_word_a_short_word_and_a_filler_word_mark_nothing(
        self,
    ) -> None:
        assert query_words("type:code the of x fusion fusion") == ["fusion"]
        assert hit_lines("the type of code\n", "type:code the of") == []

    def test_a_short_word_that_names_a_thing_marks_a_hit(self) -> None:
        assert query_words("the id of the db") == ["id", "db"]
        assert hit_lines("row = {}\nrow.id = 4\n", "id") == [2]

    def test_a_word_matches_where_a_word_starts(self) -> None:
        text = "frank = 1\nfuse_rankings()\nranks = []\n"
        assert hit_lines(text, "rank") == [2, 3]

    def test_case_folds_beyond_ascii(self) -> None:
        assert hit_lines("STRASSE = 1\n", "straße") == [1]

    def test_a_line_ends_at_a_newline_alone(self) -> None:
        """A form feed split a line where the preview counts none."""
        assert hit_lines("one\x0ctwo\nfuse\n", "fuse") == [2]

    def test_a_query_with_no_word_marks_nothing(self) -> None:
        assert hit_lines("anything\n", "") == []


class TestTheMarksOfAResult:
    TEXT = "def rank():\n    pass\n\n# fuse the ranks\n"

    def test_each_line_of_the_result_is_marked(self) -> None:
        marked, _hits = marks_of(self.TEXT, 10, range(10, 14), "rank")
        assert marked == [10, 11, 12, 13]

    def test_the_lines_that_hold_a_word_of_the_query_are_hits(self) -> None:
        _marked, hits = marks_of(self.TEXT, 10, range(10, 14), "rank")
        assert hits == {10, 13}

    def test_a_query_with_no_word_gives_no_hit(self) -> None:
        for query in ("", "type:code", "the"):
            found = marks_of(self.TEXT, 10, range(10, 12), query)
            assert found == ([10, 11], frozenset())

    def test_a_query_that_no_line_of_the_text_holds_gives_no_hit(self) -> None:
        found = marks_of(self.TEXT, 10, range(10, 12), "absent")
        assert found == ([10, 11], frozenset())

    def test_a_word_in_the_context_is_no_hit(self) -> None:
        found = marks_of(self.TEXT, 10, range(10, 12), "ranks")
        assert found == ([10, 11], frozenset())

    def test_a_text_with_no_result_has_no_mark(self) -> None:
        assert marks_of("Cannot read the file.", 1, range(0), "file") == (
            [],
            frozenset(),
        )


class TestAskAbout:
    def test_a_query_with_a_word_has_something_to_ask(self) -> None:
        assert asks_about("what resets?")
        assert asks_about("type:code what resets?")

    def test_a_query_with_no_word_has_nothing_to_ask(self) -> None:
        for query in ("", "   ", "type:code", "lang:python under:src", "type:"):
            assert not asks_about(query)

    def test_a_word_that_ends_in_a_colon_is_a_word_unless_it_is_a_filter_key(
        self,
    ) -> None:
        assert asks_about("note:")


class TestTheMarksOfAWholeResult:
    def test_each_line_is_marked_and_the_query_picks_the_hits(self) -> None:
        marked, hits = whole_marks("one\nrank here\nthree\n", 5, "rank")
        assert (marked, hits) == ([5, 6, 7], frozenset({6}))

    def test_no_query_gives_no_hit(self) -> None:
        assert whole_marks("one\ntwo", 1) == ([1, 2], frozenset())

    def test_no_text_has_no_mark(self) -> None:
        assert whole_marks("", 1) == ([], frozenset())


class TestWhichLinesWrap:
    """The window, the picker, and the chat ask one rule."""

    @staticmethod
    def session(kind: str) -> Any:
        return SimpleNamespace(settings=Settings(), kind_of=lambda _chunk: kind)

    @pytest.mark.parametrize(
        ("kind", "language", "wraps"),
        [
            ("doc", "python", True),
            ("doc", "", True),
            ("test", "markdown", True),
            ("", "markdown", True),
            ("test", "python", False),
            ("code", "", False),
        ],
    )
    def test_the_type_or_the_language_says_it(
        self, kind: str, language: str, wraps: bool
    ) -> None:
        chunk = Chunk(Path("a"), "", "section", language, "Chuck", 1, 1)
        assert LongLines().wrap(self.session(kind), chunk) is wraps

    def test_the_languages_stay_while_the_settings_do(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked: list[Settings] = []

        def languages(settings: Settings) -> frozenset[str]:
            asked.append(settings)
            return frozenset({"markdown"})

        monkeypatch.setattr(bootstrap, "document_languages", languages)
        chunk = Chunk(Path("a"), "", "section", "markdown", "Chuck", 1, 1)
        session, lines = self.session("test"), LongLines()
        first = session.settings
        assert lines.wrap(session, chunk) and lines.wrap(session, chunk)
        session.settings = replace(first, limit=7)
        assert lines.wrap(session, chunk)
        assert asked == [first, session.settings]

    def test_a_document_by_its_type_loads_no_parser(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(bootstrap, "document_languages", None)
        chunk = Chunk(Path("a"), "", "section", "markdown", "Chuck", 1, 1)
        assert LongLines().wrap(self.session("doc"), chunk)

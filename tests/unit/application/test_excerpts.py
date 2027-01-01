"""Test which parts of files an answer reads for a name of its question."""

from collections.abc import Sequence
from pathlib import Path

import pytest

from ish.application.excerpts import (
    AROUND,
    EXCERPT_CHARS,
    Excerpt,
    beside,
    choose,
    holds,
    names_of,
)
from ish.application.grep import Asked, Grepped, Line
from ish.domain.chunk import Chunk
from ish.domain.match import Match


def _group(path: str, number: int, *texts: str, hit: int = 0) -> tuple[Line, ...]:
    return tuple(
        Line(Path(path), number + at, text, at == hit) for at, text in enumerate(texts)
    )


class Files:
    """Stand in for the grep of a tree, and record what it looked for."""

    def __init__(self, **found: Sequence[tuple[Line, ...]]) -> None:
        self.found = found
        self.asked: list[tuple[Asked, bool]] = []
        self.indexed: set[Path] = set()

    def grep(self, asked: Asked, indexed: bool) -> Grepped:
        self.asked.append((asked, indexed))
        key = asked.text if asked.word else f"{asked.text}_part"
        groups = self.found.get(key, ())
        return Grepped(
            tuple(g for g in groups if (g[0].path in self.indexed) == indexed)
        )

    def chosen(self, *names: str, indexed: Sequence[str] = ()) -> list[str]:
        """Return each excerpt as its path and its first line."""
        self.indexed = {Path(path) for path in indexed}
        found = choose(names, self.grep)
        return [f"{e.lines[0].path}:{e.lines[0].number}" for e in found]


class TestTheNamesOfAQuestion:
    @pytest.mark.parametrize(
        ("query", "names"),
        [
            ("what is the reset value of PUMP_MAX?", ("PUMP_MAX",)),
            (
                "does `setSpeed` read PUMP_MAX, and when",
                ("setSpeed", "PUMP_MAX"),
            ),
            ("how does the pump start", ()),
            # A glossary and much prose hold an abbreviation.
            ("what does the HTTP server do", ()),
            ("HTTP", ()),
            # A filter is no name, and neither is a path.
            ("PUMP_MAX under:gen/OLD_MAPS label:OLD_ONE", ("PUMP_MAX",)),
            ("what is in pump_speed.py", ()),
            ("A_B C_D E_F G_H", ("A_B", "C_D", "E_F")),
            ("PUMP_MAX or PUMP_MAX", ("PUMP_MAX",)),
            # A grep refuses these.
            ("what is _", ()),
            (f"what is {'X_' * 101}", ()),
        ],
    )
    def test_they_are_whole_words_that_name_something(
        self, query: str, names: tuple[str, ...]
    ) -> None:
        assert names_of(query) == names


class TestTheChoice:
    def test_a_file_that_no_search_reads_comes_first(self) -> None:
        files = Files(PUMP_MAX=[_group("a.md", 3, "one"), _group("gen/z.h", 5, "two")])
        assert files.chosen("PUMP_MAX", indexed=["a.md"]) == ["gen/z.h:5", "a.md:3"]

    def test_each_file_name_gives_one_before_any_gives_a_second(self) -> None:
        """A tree can hold one generated file in a folder for each document."""
        files = Files(
            PUMP_MAX=[
                _group("a/map.h", 1, "one"),
                _group("a/map.h", 90, "two"),
                _group("b/map.h", 1, "three"),
                _group("b/use.c", 7, "four"),
            ]
        )
        assert files.chosen("PUMP_MAX") == [
            "a/map.h:1",
            "b/use.c:7",
            "a/map.h:90",
            "b/map.h:1",
        ]

    def test_a_copy_gives_no_second_excerpt(self) -> None:
        files = Files(
            PUMP_MAX=[_group("a/m.h", 1, "max  40"), _group("b/m.h", 9, "  max  40 ")]
        )
        assert files.chosen("PUMP_MAX") == ["a/m.h:1"]

    def test_the_names_take_turns(self) -> None:
        files = Files(
            PUMP_MAX=[_group("a.h", 1, "one"), _group("b.h", 2, "two")],
            PUMP_LOW=[_group("c.h", 3, "three")],
        )
        assert files.chosen("PUMP_MAX", "PUMP_LOW") == ["a.h:1", "c.h:3", "b.h:2"]

    def test_a_part_of_a_word_counts_when_no_file_has_the_word(self) -> None:
        """A field of a generated structure can have a prefix before the name."""
        files = Files(PUMP_MAX_part=[_group("a.h", 1, "bfPUMP_MAX : 8")])
        assert files.chosen("PUMP_MAX") == ["a.h:1"]
        assert [(asked.word, held) for asked, held in files.asked] == [
            (True, False),
            (True, True),
            (False, False),
            (False, True),
        ]

    def test_a_word_that_is_found_needs_no_second_grep(self) -> None:
        files = Files(PUMP_MAX=[_group("a.h", 1, "PUMP_MAX")])
        files.chosen("PUMP_MAX")
        assert [held for _asked, held in files.asked] == [False, True]
        asked = files.asked[0][0]
        assert (asked.context, asked.each, asked.case) == (AROUND, 2, False)

    def test_a_name_that_no_file_has_gives_nothing(self) -> None:
        assert Files().chosen("PUMP_MAX") == []


class TestTheSizeOfAnExcerpt:
    def _one(self, group: tuple[Line, ...]) -> Excerpt:
        (excerpt,) = choose(["PUMP_MAX"], Files(PUMP_MAX=[group]).grep)
        return excerpt

    def test_a_short_group_stays_whole(self) -> None:
        excerpt = self._one(_group("a.h", 4, "above", "PUMP_MAX", "below", hit=1))
        assert excerpt.text == "above\nPUMP_MAX\nbelow"
        assert excerpt.name == "PUMP_MAX"

    def test_long_lines_leave_the_ones_nearest_to_the_name(self) -> None:
        texts = [f"{at:02}{'x' * 498}" for at in range(21)]
        excerpt = self._one(_group("a.h", 1, *texts, hit=10))
        assert [line.number for line in excerpt.lines] == [9, 10, 11, 12, 13]
        assert len(excerpt.text) <= EXCERPT_CHARS

    def test_a_long_line_on_one_side_leaves_the_other_side(self) -> None:
        group = _group("a.h", 1, "x" * 4000, "PUMP_MAX", "one", "two", hit=1)
        assert self._one(group).text == "PUMP_MAX\none\ntwo"


def _chunk(path: str, start: int, end: int, text: str = "", name: str = "") -> Chunk:
    return Chunk(Path(path), text, "lines", "c", name or None, start, end)


class TestBesideTheResults:
    FIRST, SECOND = _chunk("a.c", 1, 9, "start"), _chunk("b.c", 1, 9, "set pump_max")
    NEAR = _chunk("gen/m.h", 5, 9, "PUMP_MAX 40", "PUMP_MAX")

    def _beside(self, *excerpts: Chunk) -> list[Chunk]:
        found = [Match(self.FIRST, 0.9), Match(self.SECOND, 0.8)]
        near = [Match(chunk, 0.0) for chunk in excerpts]
        return [m.chunk for m in beside(found, near, lambda chunk: chunk.text)]

    def test_the_two_take_turns(self) -> None:
        assert self._beside(self.NEAR) == [self.FIRST, self.NEAR, self.SECOND]

    def test_more_excerpts_than_results_all_stay(self) -> None:
        more = [_chunk("gen/m.h", at, at, "", "PUMP_MAX") for at in (20, 30, 40)]
        assert len(self._beside(*more)) == 5

    def test_a_result_with_the_name_on_the_same_lines_is_enough(self) -> None:
        assert self._beside(_chunk("b.c", 9, 12, "", "PUMP_MAX")) == [
            self.FIRST,
            self.SECOND,
        ]

    @pytest.mark.parametrize(
        "near",
        [
            # The result on these lines does not hold the name.
            _chunk("a.c", 3, 6, "", "PUMP_MAX"),
            _chunk("b.c", 10, 12, "", "PUMP_MAX"),
        ],
    )
    def test_any_other_excerpt_stays(self, near: Chunk) -> None:
        assert near in self._beside(near)

    def test_a_text_that_nobody_can_read_holds_no_name(self) -> None:
        assert not holds(None, "PUMP_MAX")
        assert holds("the pump_max", "PUMP_MAX")

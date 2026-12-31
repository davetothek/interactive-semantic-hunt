"""Test the ranking helpers shared by the vector store adapters."""

import unicodedata
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from ish.application.ranking import (
    LEXICAL_WEIGHT,
    MIN_FUSION_WIDTH,
    READ,
    READ_CHARS,
    READ_WORDS,
    SEMANTIC_WEIGHT,
    fuse_rankings,
    fusion_width,
    identifiers_in,
    is_code_like,
    rank,
    reorder,
    with_rows,
)
from ish.domain.chunk import Chunk
from ish.domain.match import Match


def chunk(symbol: str) -> Chunk:
    return Chunk(
        path=Path("a.py"),
        text="pass",
        kind="function",
        language="python",
        symbol=symbol,
        start_line=1,
        end_line=1,
    )


class TestIdentifiersIn:
    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("DMA control words", "DMA"),
            ("the FIFO of the bus", "FIFO"),
            ("parse_query and IshApp", "parse_query IshApp"),
            ("a plain description of an ID", ""),
        ],
    )
    def test_the_names_of_a_query(self, query: str, expected: str) -> None:
        assert identifiers_in(query) == expected


class TestIsCodeLike:
    """Verify the gate that decides whether lexical matching runs.

    Fusing a lexical ranking into a plain description costs accuracy,
    so the gate must stay closed for prose.
    """

    @pytest.mark.parametrize(
        "query",
        [
            "prune_vectors",
            "SCHEMA_VERSION",
            "IshApp action_move",
            "camelCase",
            "find the HTTP handler",
        ],
    )
    def test_names_are_code_like(self, query: str) -> None:
        assert is_code_like(query) is True

    @pytest.mark.parametrize(
        "query",
        [
            "compute similarity between two vectors",
            "read a toml configuration file",
            "how does the index decide what changed",
            "",
        ],
    )
    def test_prose_is_not(self, query: str) -> None:
        assert is_code_like(query) is False

    def test_short_acronym_is_not_enough(self) -> None:
        """Two capitals is ordinary prose, not a name."""
        assert is_code_like("DO the thing") is False


class TestFuseRankings:
    """Verify weighted Reciprocal Rank Fusion."""

    def test_agreement_wins(self) -> None:
        a, b, c = chunk("a"), chunk("b"), chunk("c")
        fused = fuse_rankings([([b, a, c], 1.0), ([b, c, a], 1.0)], limit=3)
        assert fused[0] == b

    def test_weight_favours_the_stronger_list(self) -> None:
        """The semantic list must outrank the lexical one on a tie."""
        a, b = chunk("a"), chunk("b")
        fused = fuse_rankings(
            [([a, b], SEMANTIC_WEIGHT), ([b, a], LEXICAL_WEIGHT)], limit=2
        )
        assert fused[0] == a

    def test_equal_weights_make_it_a_tie_broken_by_order(self) -> None:
        a, b = chunk("a"), chunk("b")
        fused = fuse_rankings([([a, b], 1.0), ([b, a], 1.0)], limit=2)
        assert set(fused) == {a, b}

    def test_limit_is_applied(self) -> None:
        many = [chunk(str(i)) for i in range(10)]
        assert len(fuse_rankings([(many, 1.0)], limit=3)) == 3

    def test_empty_input(self) -> None:
        assert fuse_rankings([], limit=5) == []

    def test_a_chunk_in_one_list_still_ranks(self) -> None:
        a, b = chunk("a"), chunk("b")
        fused = fuse_rankings([([a], SEMANTIC_WEIGHT), ([b], LEXICAL_WEIGHT)], 2)
        assert fused == [a, b]


class TestRank:
    """Verify the policy every store shares, against recorded primitives."""

    def _primitives(self, order: list[str], by_name: list[str]):
        asked: dict[str, tuple] = {}

        def semantic(vector, top, keep):
            asked["semantic"] = (top, keep)
            return [Match(chunk(name), 1.0 - n / 10) for n, name in enumerate(order)][
                :top
            ]

        def lexical(text, top, keep):
            asked["lexical"] = (text, top, keep)
            return [chunk(name) for name in by_name][:top]

        return semantic, lexical, asked

    def test_prose_asks_the_vector_half_for_the_page_only(self) -> None:
        semantic, lexical, asked = self._primitives(["a", "b", "c"], ["c"])
        keep = lambda c: True  # noqa: E731

        found = rank(
            [1.0], "a plain description", 2, keep, semantic=semantic, lexical=lexical
        )

        assert [m.chunk.symbol for m in found] == ["a", "b"]
        assert asked == {"semantic": (2, keep)}

    def test_an_identifier_fuses_both_halves(self) -> None:
        semantic, lexical, asked = self._primitives(["a", "b", "c"], ["c"])

        found = rank([1.0], "some_name", 2, None, semantic=semantic, lexical=lexical)

        # c is ranked by both halves, so it beats a, which only one saw.
        assert [m.chunk.symbol for m in found] == ["c", "a"]
        assert asked["semantic"][0] == fusion_width(2) == MIN_FUSION_WIDTH
        assert asked["lexical"] == ("some_name", MIN_FUSION_WIDTH, None)

    def test_the_lexical_half_matches_the_names_alone(self) -> None:
        """The plain words of a query matched every heading that held them.

        "DMA control words sent to the host" lifted 14 sections titled
        "... Control" above the section the vector ranked first.
        """
        semantic, lexical, asked = self._primitives(["a"], ["a"])
        rank(
            [1.0],
            "where does IshApp read the some_name control",
            2,
            None,
            semantic=semantic,
            lexical=lexical,
        )
        assert asked["lexical"][0] == "IshApp some_name"

    def test_the_score_stays_the_cosine(self) -> None:
        semantic, lexical, _ = self._primitives(["a", "b"], ["b"])
        found = rank([1.0], "some_name", 2, None, semantic=semantic, lexical=lexical)
        assert {m.chunk.symbol: m.score for m in found} == {"a": 1.0, "b": 0.9}

    def test_a_chunk_only_the_lexical_half_knows_scores_zero(self) -> None:
        semantic, lexical, _ = self._primitives(["a"], ["z"])
        found = rank([1.0], "some_name", 5, None, semantic=semantic, lexical=lexical)
        assert [(m.chunk.symbol, m.score) for m in found] == [("a", 1.0), ("z", 0.0)]

    def test_no_lexical_hit_keeps_the_vector_order(self) -> None:
        semantic, lexical, _ = self._primitives(["a", "b", "c"], [])
        found = rank([1.0], "some_name", 2, None, semantic=semantic, lexical=lexical)
        assert [m.chunk.symbol for m in found] == ["a", "b"]

    def test_the_fusion_width_grows_with_the_page(self) -> None:
        assert fusion_width(1) == MIN_FUSION_WIDTH
        assert fusion_width(100) == 400

    def test_a_wide_page_offers_no_more_than_itself(self) -> None:
        """Each chunk of a slice is built, once for each index."""
        assert fusion_width(200) == 400
        assert fusion_width(5000) == 5000


class TestReorder:
    """The last order of the candidates, from their types, texts, and names."""

    def _order(
        self,
        query: str,
        scores: dict[str, float],
        *,
        kinds: dict[str, str] | None = None,
        texts: dict[str, str] | None = None,
        limit: int = 10,
    ) -> list[str]:
        self.read: list[str] = []

        def texts_of(chunks, most):
            self.read += [c.symbol for c in chunks]
            return {c: (texts or {}).get(c.symbol, "")[:most] for c in chunks}

        found = reorder(
            query,
            [Match(chunk(symbol), score) for symbol, score in scores.items()],
            limit,
            kind_of=lambda c: (kinds or {}).get(c.symbol, "code"),
            texts_of=texts_of,
        )
        assert all(match.score == scores[match.chunk.symbol] for match in found)
        return [str(match.chunk.symbol) for match in found]

    def test_code_stands_above_the_test_that_repeats_its_words(self) -> None:
        order = self._order(
            "load the settings",
            {"two": 0.74, "three": 0.73, "one": 0.71},
            kinds={"two": "test", "three": "doc"},
        )
        assert order == ["one", "three", "two"]

    def test_a_much_better_test_stays_first(self) -> None:
        order = self._order(
            "load the settings", {"two": 0.8, "one": 0.7}, kinds={"two": "test"}
        )
        assert order == ["two", "one"]

    @pytest.mark.parametrize("word", ["test", "Tests", "tested", "testing"])
    def test_a_query_for_a_test_puts_the_test_first(self, word: str) -> None:
        order = self._order(
            f"how is the load {word}",
            {"one": 0.74, "two": 0.71},
            kinds={"two": "test"},
        )
        assert order == ["two", "one"]

    @pytest.mark.parametrize("verb", ["to test", "To Test", "to benchmark"])
    def test_the_verb_test_leaves_a_test_where_it_is(self, verb: str) -> None:
        query = f"break the load {verb} the retry"
        near = {"one": 0.74, "two": 0.71}
        assert self._order(query, near, kinds={"two": "test"}) == ["one", "two"]
        nearer = {"one": 0.71, "two": 0.74}
        assert self._order(query, nearer, kinds={"two": "test"}) == ["two", "one"]

    @pytest.mark.parametrize("noun", ["tests", "testing", "benchmarks", "a test"])
    def test_a_noun_after_to_still_asks_for_a_test(self, noun: str) -> None:
        order = self._order(
            f"what does the build pass to {noun}",
            {"one": 0.74, "two": 0.71},
            kinds={"two": "test"},
        )
        assert order == ["two", "one"]

    def test_the_verb_is_no_word_to_look_for_in_the_texts(self) -> None:
        order = self._order(
            "raise the alarm to test it",
            {"one": 0.72, "two": 0.71},
            kinds={"two": "test"},
            texts={"one": "raise the alarm", "two": "test the alarm: raise, test"},
        )
        assert order == ["one", "two"]

    def test_a_noun_beside_the_verb_still_asks_for_a_test(self) -> None:
        order = self._order(
            "which tests break the load to test the retry",
            {"one": 0.74, "two": 0.71},
            kinds={"two": "test"},
        )
        assert order == ["two", "one"]

    def test_the_words_of_the_text_decide_between_near_scores(self) -> None:
        order = self._order(
            "retry after a timeout",
            {"one": 0.72, "two": 0.70},
            texts={"one": "return the page", "two": "on timeout: retries += 1"},
        )
        assert order == ["two", "one"]

    def test_a_word_counts_where_a_word_starts(self) -> None:
        """The letters of "art" are in "start", and say nothing about art."""
        order = self._order(
            "the art page",
            {"one": 0.72, "two": 0.70},
            texts={"one": "start start start", "two": "show art_page"},
        )
        assert order == ["two", "one"]

    def test_a_word_of_a_script_with_no_spaces_counts_anywhere(self) -> None:
        order = self._order(
            "\u8a2d\u5b9a \u4fdd\u5b58",
            {"one": 0.72, "two": 0.70},
            texts={"one": "x", "two": "\u65b0\u3057\u3044\u8a2d\u5b9a\u3092"},
        )
        assert order == ["two", "one"]

    def test_filler_words_alone_keep_the_order(self) -> None:
        scores = {"one": 0.72, "two": 0.70}
        assert self._order("how is it", scores, texts={"two": "how is it"}) == [
            "one",
            "two",
        ]

    @pytest.mark.parametrize("query", ["load", "Box.load", "Box::load"])
    def test_a_name_finds_the_chunk_of_that_name(self, query: str) -> None:
        order = self._order(query, {"_load": 0.8, "loader": 0.78, "Box.load": 0.6})
        assert order[0] == "Box.load"

    @pytest.mark.parametrize("query", ["load_all", "Box.load", "Box::load", "HTTP"])
    def test_a_query_of_one_name_reads_no_text(self, query: str) -> None:
        self._order(query, {"_load": 0.8, "Box.load": 0.6})
        assert self.read == []

    def test_a_plain_word_alone_reads_the_texts(self) -> None:
        """The word can be a name or a subject."""
        order = self._order(
            "retry", {"one": 0.72, "two": 0.70}, texts={"two": "retry the page"}
        )
        assert order == ["two", "one"]

    def test_a_name_in_a_sentence_lifts_its_chunk(self) -> None:
        order = self._order(
            "what does load_all do", {"load": 0.75, "Box::load_all": 0.70}
        )
        assert order == ["Box::load_all", "load"]

    def test_the_name_itself_lifts_a_chunk_past_its_words(self) -> None:
        """Both symbols hold the words of the name, and one is the name."""
        order = self._order(
            "what does load_all do", {"load_all_pages": 0.72, "load_all": 0.70}
        )
        assert order == ["load_all", "load_all_pages"]

    @pytest.mark.parametrize(
        ("query", "symbol"),
        [
            ("parse_config", "parse_config_file"),
            ("parse_config", "_parse_config"),
            ("HTTP", "HTTPServer"),
            ("Box.parse_config", "Box.parse_config_file"),
        ],
    )
    def test_a_name_lifts_a_symbol_that_holds_it(self, query: str, symbol: str) -> None:
        order = self._order(
            query, {"other": 0.70, "more": 0.698, "third": 0.697, symbol: 0.69}
        )
        assert order[0] == symbol

    def test_a_part_of_a_name_says_more_than_its_words(self) -> None:
        order = self._order("parse_config", {"other": 0.8, "parse_config_file": 0.65})
        assert order[0] == "parse_config_file"

    def test_the_whole_name_stands_above_a_part(self) -> None:
        order = self._order(
            "parse_config", {"parse_config_file": 0.9, "parse_config": 0.5}
        )
        assert order == ["parse_config", "parse_config_file"]

    def test_a_name_that_only_the_words_found_comes_first(self) -> None:
        """The lexical half gives a chunk far from the query a score of 0."""
        order = self._order("parse_config", {"a": 0.9, "b": 0.8, "parse_config": 0.0})
        assert order[0] == "parse_config"

    def test_a_question_with_no_spaces_is_no_name(self) -> None:
        self._order("\u8a2d\u5b9a\u3092\u4fdd\u5b58", {"one": 0.72})
        assert self.read == ["one"]

    @pytest.mark.parametrize(
        ("query", "text"),
        [
            ("where are queries merged", "merge the queries"),
            ("where are queries merged", "merge the query"),
            ("which entries", "entries"),
            ("find the bytes", "readBytes"),
            ("find the readBytes call", "x = read(bytes)"),
        ],
    )
    def test_the_forms_of_a_word_count(self, query: str, text: str) -> None:
        order = self._order(query, {"one": 0.72, "two": 0.70}, texts={"two": text})
        assert order == ["two", "one"]

    def test_the_name_of_the_file_counts(self) -> None:
        here = Match(replace(chunk("one"), path=Path("retry.py")), 0.70)
        there = Match(chunk("two"), 0.72)
        found = reorder(
            "how a retry works",
            [there, here],
            5,
            kind_of=lambda _c: "code",
            texts_of=lambda _c, _most: {},
        )
        assert found == [here, there]

    def test_a_rare_word_says_more_than_a_common_one(self) -> None:
        order = self._order(
            "page timeout",
            {"one": 0.71, "two": 0.70, "three": 0.60, "four": 0.60},
            texts={"one": "page", "two": "timeout", "three": "page", "four": "page"},
        )
        assert order[:2] == ["two", "one"]

    def test_a_short_text_says_more_than_a_long_one(self) -> None:
        order = self._order(
            "the timeout value",
            {"one": 0.71, "two": 0.70},
            texts={"one": "timeout " + "x " * 500, "two": "timeout"},
        )
        assert order == ["two", "one"]

    def test_only_the_start_of_a_text_is_read(self) -> None:
        order = self._order(
            "the timeout value",
            {"one": 0.71, "two": 0.70},
            texts={"two": " " * READ_CHARS + "timeout"},
        )
        assert order == ["one", "two"]

    def test_only_the_first_words_of_a_long_query_count(self) -> None:
        """A pasted log holds thousands of words, and each takes a pass."""
        words = [
            f"zz{chr(97 + at // 26)}{chr(97 + at % 26)}" for at in range(READ_WORDS)
        ]
        order = self._order(
            " ".join([*words, "timeout"]),
            {"one": 0.71, "two": 0.70},
            texts={"two": "timeout"},
        )
        assert order == ["one", "two"]

    def test_a_plain_word_of_a_sentence_is_no_name(self) -> None:
        order = self._order("where we load pages", {"one": 0.72, "load": 0.55})
        assert order == ["one", "load"]

    def test_a_heading_gains_nothing_from_its_name(self) -> None:
        order = self._order(
            "Install",
            {"Guide > Install": 0.7, "Install": 0.69},
            kinds={"Guide > Install": "doc"},
        )
        assert order == ["Install", "Guide > Install"]

    def test_a_large_tree_gets_its_words_read_past_the_first_hundred(self) -> None:
        scores = {f"c{at}": 0.8 - at / 10000 for at in range(160)}
        order = self._order("find the word", scores, texts={"c150": "word"})
        assert order[0] == "c150"

    def test_only_the_best_candidates_are_read(self) -> None:
        scores = {f"c{at}": 0.9 - at / 1000 for at in range(READ + 5)}
        order = self._order(
            "find the word", scores, texts={f"c{READ + 1}": "word"}, limit=READ + 5
        )
        assert len(self.read) == READ
        assert order == list(scores)

    def test_a_named_chunk_below_the_best_still_comes_up(self) -> None:
        scores = {f"c{at}": 0.9 - at / 1000 for at in range(READ + 5)}
        order = self._order("deep", scores | {"deep": 0.7})
        assert order[0] == "deep"

    def test_the_limit_is_applied(self) -> None:
        assert self._order("a page", {"one": 0.8, "two": 0.7}, limit=1) == ["one"]

    def test_no_candidate_gives_no_result(self) -> None:
        assert self._order("find a page", {}) == []

    def test_a_chunk_with_no_name_is_a_candidate_too(self) -> None:
        nameless = Match(replace(chunk("x"), symbol=None), 0.7)
        kept = reorder(
            "load_all",
            [nameless],
            5,
            kind_of=lambda _c: "code",
            texts_of=lambda _c, _most: {},
        )
        assert kept == [nameless]


class TestWithRows:
    """The chunks with a row that defines a name of the query."""

    def _order(
        self,
        query: str,
        order: list[str],
        rows: dict[str, list[str]],
        kinds: dict[str, str] | None = None,
    ) -> list[str]:
        self.asked: list[str] = []

        def rows_of(names: Sequence[str]) -> list[list[Match]]:
            assert not self.asked, "one call takes every name"
            self.asked += names
            return [
                [Match(chunk(symbol), 0.5) for symbol in rows.get(name, [])]
                for name in names
            ]

        matches = [Match(chunk(symbol), 0.9) for symbol in order]
        found = with_rows(
            query,
            matches,
            rows_of=rows_of,
            kind_of=lambda c: (kinds or {}).get(c.symbol, "doc"),
        )
        # A chunk that the search found keeps the match of the search.
        assert [m.score for m in found] == [
            0.9 if m.chunk.symbol in order else 0.5 for m in found
        ]
        return [str(match.chunk.symbol) for match in found]

    @pytest.mark.parametrize("query", ["PUMP_MAX", "pump_max?", "`PUMP_MAX`"])
    def test_a_query_of_one_name_puts_its_row_first(self, query: str) -> None:
        name = query.strip("?`")
        rows = {name: ["table"]}
        assert self._order(query, ["a", "b", "table"], rows) == ["table", "a", "b"]
        # The search itself can miss the table.
        assert self._order(query, ["a", "b"], rows) == ["table", "a", "b"]
        assert self._order(query, [], rows) == ["table"]

    def test_each_copy_of_the_table_comes_first_in_the_order_of_the_search(
        self,
    ) -> None:
        rows = {"PUMP_MAX": ["new", "three", "one", "two"]}
        order = self._order("PUMP_MAX", ["one", "a", "two", "three"], rows)
        assert order == ["one", "two", "three", "new", "a"]

    def test_the_code_of_that_name_stays_above_the_row(self) -> None:
        rows = {"PUMP_MAX": ["table"]}
        order = ["x::PUMP_MAX", "PUMP_MAX_STEP", "PUMP_MAX", "table"]
        kinds = {"x::PUMP_MAX": "code", "PUMP_MAX_STEP": "code"}
        assert self._order("PUMP_MAX", order, rows, kinds) == [
            "x::PUMP_MAX",
            "table",
            "PUMP_MAX_STEP",
            "PUMP_MAX",
        ]

    def test_in_a_sentence_the_rows_take_turns_with_the_others(self) -> None:
        rows = {"PUMP_MAX": ["t1", "t2", "t3", "t4"]}
        order = self._order("why is PUMP_MAX low", ["a", "b", "c", "d", "t4"], rows)
        assert order == ["a", "t4", "b", "t1", "c", "t2", "d"]

    def test_a_row_at_its_place_or_above_it_moves_nothing(self) -> None:
        rows = {"PUMP_MAX": ["table"]}
        for order in (["table", "a", "b"], ["a", "table", "b"]):
            assert self._order("why is PUMP_MAX low", order, rows) == order

    def test_each_name_of_a_sentence_gets_a_row_before_a_second_one(self) -> None:
        rows = {"PUMP_MAX": ["p1", "p2"], "FLOW_MIN": ["f1", "f2"]}
        order = self._order("is PUMP_MAX above FLOW_MIN", ["a", "b", "c"], rows)
        assert order == ["a", "p1", "b", "f1", "c", "p2"]

    def test_a_query_with_no_such_name_keeps_its_order(self) -> None:
        order = ["a", "PUMP_MAX", "b"]
        for query in ("PUMP_MAX", "PUMP_MAX of the pump", "how fast is a pump", ""):
            assert self._order(query, order, {}) == order

    def test_plain_words_and_abbreviations_ask_for_no_row(self) -> None:
        """A glossary has a row for each abbreviation, and prose is full of them."""
        rows = {"PID": ["glossary"]}
        assert self._order("how does the PID loop work", ["a"], rows) == ["a"]
        assert self.asked == []
        assert self._order("PID", ["a"], rows) == ["glossary", "a"]
        self._order("read CTRL2 of the pump", ["a"], rows)
        assert self.asked == ["CTRL2"]

    @pytest.mark.parametrize("query", ["{}", "what does {} do"])
    @pytest.mark.parametrize(
        "word",
        [
            "pump_speed.py",
            "src/pump_speed.py",
            "src/pump_speed",
            "plant\\pump_speed",
            "Pump.pump_speed",
            "Pump::pump_speed",
            "pump_speed=3",
            "pump_speed-max",
            "3pump_speed",
        ],
    )
    def test_a_word_that_only_holds_a_name_asks_for_no_row(
        self, query: str, word: str
    ) -> None:
        rows = {"pump_speed": ["table"]}
        assert self._order(query.format(word), ["a", "b"], rows) == ["a", "b"]
        assert self.asked == []

    @pytest.mark.parametrize(
        "word", ["pump_speed.", "(pump_speed)", "`pump_speed`,", '"pump_speed"?']
    )
    def test_the_marks_around_a_name_do_not_count(self, word: str) -> None:
        rows = {"pump_speed": ["table"]}
        assert self._order(word, ["a", "b"], rows) == ["table", "a", "b"]
        assert self._order(f"is {word} low", ["a", "b"], rows) == ["a", "table", "b"]

    def test_a_name_in_either_form_of_unicode(self) -> None:
        name = "M\u00c5LE_R\u00c5DE"
        rows = {name: ["table"]}
        for form in ("NFC", "NFD"):
            query = unicodedata.normalize(form, name)
            assert self._order(query, ["a"], rows) == ["table", "a"]

    def test_a_pasted_log_asks_for_a_bounded_count_of_names(self) -> None:
        names = " ".join(f"PUMP_{at}" for at in range(READ_WORDS * 2))
        self._order(f"{names} {names}", ["a"], {})
        assert len(self.asked) == READ_WORDS

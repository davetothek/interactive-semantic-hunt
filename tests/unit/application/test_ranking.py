"""Test the ranking helpers shared by the vector store adapters."""

from dataclasses import replace
from pathlib import Path

import pytest

from ish.application.ranking import (
    LEXICAL_WEIGHT,
    MIN_FUSION_WIDTH,
    READ,
    SEMANTIC_WEIGHT,
    fuse_rankings,
    fusion_width,
    identifiers_in,
    is_code_like,
    rank,
    reorder,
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

        def texts_of(chunks):
            self.read += [c.symbol for c in chunks]
            return {c: (texts or {}).get(c.symbol, "") for c in chunks}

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
        assert self.read == []

    def test_a_name_in_a_sentence_lifts_its_chunk(self) -> None:
        order = self._order(
            "what does load_all do", {"load": 0.75, "Box::load_all": 0.70}
        )
        assert order == ["Box::load_all", "load"]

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
            "load_all", [nameless], 5, kind_of=lambda _c: "code", texts_of=lambda _c: {}
        )
        assert kept == [nameless]

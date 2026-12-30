"""Test what a label filter asks of the labels of a file."""

import pytest

from ish.domain.labels import (
    is_label,
    label_groups,
    label_of,
    label_test,
    label_words,
    leaves_out,
)


class TestTheWordsOfAGroup:
    @pytest.mark.parametrize(
        ("group", "words"),
        [
            ("board", ("board",)),
            ("board,specs", ("board", "specs")),
            ("-old", ("-old",)),
            ("board, -old ,board", ("board", "-old")),
            ("- old", ("-old",)),
        ],
    )
    def test_each_word_once(self, group: str, words: tuple[str, ...]) -> None:
        assert label_words(group) == words

    @pytest.mark.parametrize("group", ["", ",", "-", " - ", "-,", "-,-"])
    def test_a_half_typed_word_names_no_label(self, group: str) -> None:
        assert label_words(group) == ()

    def test_the_label_behind_the_sign(self) -> None:
        assert label_of("-old") == "old"
        assert label_of("board-old") == "board-old"


class TestTheGroupsOfAFilter:
    def test_each_one_that_names_a_label_once(self) -> None:
        given = ["board, -", "-", "", "-old", " board", ",- draft"]
        assert label_groups(given) == ("board", "-old", "-draft")

    def test_none_for_half_typed_words(self) -> None:
        assert label_groups(["-", "-,", " "]) == ()


class TestLeavingOut:
    @pytest.mark.parametrize("groups", [("-old",), ("board,-old",), ("board", " -old")])
    def test_one_sign_is_enough(self, groups: tuple[str, ...]) -> None:
        assert leaves_out(groups)

    @pytest.mark.parametrize(
        "groups", [(), ("board",), ("fw-specs,board",), ("-",), ("board,-", " - ")]
    )
    def test_a_plain_label_or_a_sign_alone_does_not(
        self, groups: tuple[str, ...]
    ) -> None:
        assert not leaves_out(groups)


class TestTheTestOfAFile:
    """One function decides whether the labels of a file pass the groups."""

    @pytest.mark.parametrize("groups", [(), ("",), ("-",), ("-,", " ")])
    def test_no_label_narrows_nothing(self, groups: tuple[str, ...]) -> None:
        assert label_test(groups) is None

    @pytest.mark.parametrize(
        ("groups", "held", "passes"),
        [
            (("board",), "board", True),
            (("board",), "specs", False),
            (("board",), "", False),
            (("board,specs",), "specs", True),
            (("board", "specs"), "specs", False),
            (("board", "specs"), "board specs", True),
            (("-old",), "", True),
            (("-old",), "board", True),
            (("-old",), "old", False),
            (("-old",), "board old", False),
            (("-old,-draft",), "draft", False),
            (("-old,-draft",), "old", False),
            (("-old,-draft",), "board", True),
            (("board,-old",), "board", True),
            (("board,-old",), "board old", False),
            (("board,-old",), "specs", False),
            (("board,-old",), "", False),
            (("board,specs,-old",), "specs", True),
            (("board", "-old"), "board", True),
            (("board", "-old"), "board old", False),
            (("board,-old", "specs,-draft"), "board specs", True),
            (("board,-old", "specs,-draft"), "board specs draft", False),
            (("old,-old",), "old", False),
        ],
    )
    def test_the_labels_a_file_holds(
        self, groups: tuple[str, ...], held: str, passes: bool
    ) -> None:
        test = label_test(groups)
        assert test is not None
        assert test(frozenset(held.split())) is passes


class TestIsLabel:
    """One rule says what a label is, for an option and for a source."""

    @pytest.mark.parametrize("text", ["board", "hwe-2", "_old", "v1.2", "7"])
    def test_one_word_is_a_label(self, text: str) -> None:
        assert is_label(text)

    @pytest.mark.parametrize(
        "text", ["", "two words", "-draft", ".old", "a,b", "a:b", "board\n", "spécs"]
    )
    def test_any_other_text_is_none(self, text: str) -> None:
        assert not is_label(text)

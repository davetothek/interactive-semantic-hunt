"""Test the reason and the next step of an empty list."""

import pytest

from ish.application.filters import Filters
from ish.interfaces.nothing import Nothing, nothing_found, typing_filter

NAMES = {
    "lang:": ["cpp", "python"],
    "type:": ["code", "doc"],
    "label:": ["Guide", "manual"],
    "under:": ["docs", "src"],
}


def offered(key: str) -> list[str]:
    return NAMES[key]


def unknown(_key: str) -> list[str]:
    return []


class TestAFilterWordHalfTyped:
    @pytest.mark.parametrize(
        "query",
        ["type:", "boot type:c", "lang:py", "lang:cpp,p", "label:gui", "under:do"],
    )
    def test_it_is_not_a_search_yet(self, query: str) -> None:
        assert typing_filter(query, offered)

    @pytest.mark.parametrize(
        "query",
        [
            "",
            "boot",
            "type:code",
            "type:c ",
            "type:c boot",
            "lang:cobol",
            "label:guide",
            "http://c",
            "under:lib",
        ],
    )
    def test_any_other_text_is(self, query: str) -> None:
        assert not typing_filter(query, offered)

    @pytest.mark.parametrize(
        ("query", "typing"),
        [
            ("under:/", True),
            ("under:/do", True),
            ("under:/docs", False),
            ("under:/docs/", False),
            ("under:/docs/gui", True),
            ("under:do", True),
            ("under:docs", False),
        ],
    )
    def test_a_folder_needs_no_slash_at_its_ends(
        self, query: str, typing: bool
    ) -> None:
        """A search under ``/docs`` reads that folder, as one under ``/docs/`` does."""
        folders = ["/docs/", "/docs/guide/", "/src/"]
        assert typing_filter(query, lambda key: folders) is typing

    def test_a_key_alone_needs_no_names(self) -> None:
        assert typing_filter("type:", unknown)
        assert not typing_filter("type:c", unknown)


class TestNothingFound:
    @pytest.mark.parametrize(
        ("query", "nothing"),
        [
            ("red walrus", Nothing("No results for red walrus.")),
            ("", Nothing("No results.")),
            (
                "walrus type:doc",
                Nothing(
                    "No results for walrus with type:doc.",
                    "Remove type:doc to search all.",
                ),
            ),
            (
                "under:lib",
                Nothing("Nothing passes under:lib.", "Remove under:lib to search all."),
            ),
            (
                "walrus lang:cobol",
                Nothing(
                    "No language has the name cobol.",
                    "Press Tab after lang: to see the names.",
                ),
            ),
            (
                "label:guide,other",
                Nothing(
                    "No label has the name other.",
                    "Press Tab after label: to see the names.",
                ),
            ),
        ],
    )
    def test_it_says_why_and_what_helps(self, query: str, nothing: Nothing) -> None:
        assert nothing_found(query, offered) == nothing

    @pytest.mark.parametrize(
        ("query", "beside", "nothing"),
        [
            (
                "walrus",
                Filters(type=("doc",)),
                Nothing(
                    "No results for walrus with type:doc.",
                    "Start a search without type:doc.",
                ),
            ),
            (
                "walrus lang:python",
                Filters(type=("doc",), under="lib"),
                Nothing(
                    "No results for walrus with lang:python type:doc under:lib.",
                    "Remove lang:python, or start a search without type:doc under:lib.",
                ),
            ),
            (
                "walrus type:code",
                Filters(type=("doc",)),
                Nothing(
                    "No results for walrus with type:code.",
                    "Remove type:code to search with type:doc.",
                ),
            ),
            (
                "walrus label:guide",
                Filters(label=("manual", "guide")),
                Nothing(
                    "No results for walrus with label:manual label:guide.",
                    "Remove label:guide, or start a search without label:manual.",
                ),
            ),
            (
                "walrus lang:python",
                Filters(type=("dco",)),
                Nothing(
                    "No type has the name dco.", "Start a search without type:dco."
                ),
            ),
        ],
        ids=["beside", "both", "query-wins", "labels-join", "wrong-name"],
    )
    def test_a_filter_beside_the_query_is_named_too(
        self, query: str, beside: Filters, nothing: Nothing
    ) -> None:
        """A person cannot remove a filter that the query does not show."""
        assert nothing_found(query, offered, beside) == nothing

    def test_a_name_that_nobody_can_check_is_not_refused(self) -> None:
        assert nothing_found("lang:cobol", unknown) == Nothing(
            "Nothing passes lang:cobol.", "Remove lang:cobol to search all."
        )

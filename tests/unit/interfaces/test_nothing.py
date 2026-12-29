"""Test the reason and the next step of an empty list."""

import pytest

from ish.application.filters import Filters
from ish.interfaces.nothing import (
    EMPTY_INDEX,
    Nothing,
    nothing_found,
    typing_filter,
    why_empty,
)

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

    def test_a_name_that_nobody_can_check_is_not_refused(self) -> None:
        assert nothing_found("lang:cobol", unknown) == Nothing(
            "Nothing passes lang:cobol.", "Remove lang:cobol to search all."
        )


class TestWhyEmpty:
    """The settings can hold a filter that no person typed."""

    @pytest.mark.parametrize(
        ("query", "used", "nothing"),
        [
            ("", Filters(), Nothing(EMPTY_INDEX)),
            ("", Filters(type=("doc",)), Nothing("Nothing passes type:doc.")),
            (
                "walrus",
                Filters(type=("doc",)),
                Nothing("No results for walrus with type:doc."),
            ),
            (
                "walrus type:doc",
                Filters(type=("doc",)),
                Nothing(
                    "No results for walrus with type:doc.",
                    "Remove type:doc to search all.",
                ),
            ),
        ],
    )
    def test_it_offers_to_remove_only_what_was_typed(
        self, query: str, used: Filters, nothing: Nothing
    ) -> None:
        assert why_empty(query, used, offered) == nothing

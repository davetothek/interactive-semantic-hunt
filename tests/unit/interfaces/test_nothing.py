"""Test the reason and the next step of an empty list."""

import pytest

from ish.application.filters import Filters
from ish.interfaces.nothing import (
    EMPTY_INDEX,
    Nothing,
    nothing_found,
    to_search,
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


def folders(_key: str) -> list[str]:
    """Return the folders as a tree offers them, with a slash at each end."""
    return ["/docs/", "/src/", "/tests/unit/"]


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
        "value", ["/src", "src", "/src/", "src/", "/tests/unit", "/tests", "/src/ish"]
    )
    def test_a_folder_needs_no_slash_at_its_end(self, value: str) -> None:
        """``under:/src`` never searched, because the offered name is ``/src/``."""
        assert not typing_filter(f"x under:{value}", folders)

    @pytest.mark.parametrize("value", ["/", "/s", "s", "/tests/un", "docs,/s"])
    def test_the_start_of_a_folder_is_half_typed(self, value: str) -> None:
        assert typing_filter(f"x under:{value}", folders)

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


class TestWhatToSearchFor:
    """A half-typed filter dropped the search in flight, and an older answer stayed."""

    @pytest.mark.parametrize(
        ("query", "shown"),
        [
            # The answer of the words before the filter word is on the screen.
            ("boot type:", "boot"),
            ("boot  type:c", " boot "),
            ("type:", ""),
            # So is one that the word gave on its way.
            ("boot type:", "boot type"),
            ("boot type:c", "boot ty"),
            ("boot type:c", "boot type:code"),
        ],
    )
    def test_the_answer_of_the_query_before_stays(self, query: str, shown: str) -> None:
        assert to_search(query, shown, offered) is None

    @pytest.mark.parametrize(
        ("query", "shown", "wanted"),
        [
            ("boot type:", "", "boot"),
            ("boot type:c", "walrus", "boot"),
            ("boot type:", "boot walrus", "boot"),
            ("lang:cpp boot type:", "boot", "lang:cpp boot"),
            ("type:", "walrus boot", ""),
        ],
    )
    def test_the_words_before_it_take_the_place_of_another_answer(
        self, query: str, shown: str, wanted: str
    ) -> None:
        assert to_search(query, shown, offered) == wanted

    @pytest.mark.parametrize("query", ["", "boot", "boot type:code", "boot type:c "])
    def test_any_other_query_is_searched_as_it_is(self, query: str) -> None:
        assert to_search(query, "boot", offered) == query

    def test_a_front_end_that_shows_nothing_yet_searches_the_whole(self) -> None:
        assert to_search("boot type:c", None, offered) == "boot type:c"

    def test_a_key_alone_is_no_word_to_search_for(self) -> None:
        assert to_search("boot type:", None, offered) == "boot"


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


class TestWhyEmpty:
    """The settings can hold a filter that no person typed."""

    @pytest.mark.parametrize(
        ("query", "configured", "nothing"),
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
                Filters(),
                Nothing(
                    "No results for walrus with type:doc.",
                    "Remove type:doc to search all.",
                ),
            ),
            # The filter of the settings stays, so the search still does not
            # read all.
            (
                "walrus type:doc",
                Filters(under="src/"),
                Nothing(
                    "No results for walrus with type:doc under:src/.",
                    "Remove type:doc to search more.",
                ),
            ),
            (
                "under:docs/",
                Filters(under="src/"),
                Nothing(
                    "Nothing passes under:docs/.", "Remove under:docs/ to search more."
                ),
            ),
            # The settings hold the same filter, so to remove it changes nothing.
            (
                "walrus type:doc",
                Filters(type=("doc",)),
                Nothing("No results for walrus with type:doc."),
            ),
            # Tab finishes a word of the query, and this one is in the settings.
            (
                "walrus type:doc",
                Filters(lang=("cobol",)),
                Nothing("No language has the name cobol."),
            ),
            (
                "walrus lang:cobol",
                Filters(type=("doc",)),
                Nothing(
                    "No language has the name cobol.",
                    "Press Tab after lang: to see the names.",
                ),
            ),
        ],
    )
    def test_it_offers_to_remove_only_what_was_typed(
        self, query: str, configured: Filters, nothing: Nothing
    ) -> None:
        assert why_empty(query, configured, offered) == nothing

"""Test the reason and the next step of an empty list."""

import pytest

from ish.application.filters import Filters, parse_query
from ish.interfaces.nothing import (
    EMPTY_INDEX,
    Nothing,
    beside_results,
    kept_values,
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


class TestALabelLeftOut:
    """The name behind the ``-`` is the label, for the wait and for the reason."""

    @pytest.mark.parametrize(
        "query",
        ["label:-", "x label:-", "label:-gui", "label:-G", "x label:manual,-gui"],
    )
    def test_the_start_of_a_name_is_half_typed(self, query: str) -> None:
        assert typing_filter(query, offered)

    @pytest.mark.parametrize("query", ["label:-guide", "label:-old", "label:-gui x"])
    def test_a_whole_name_or_a_wrong_one_is_a_search(self, query: str) -> None:
        assert not typing_filter(query, offered)

    def test_no_other_filter_reads_the_sign(self) -> None:
        assert not typing_filter("type:-c", offered)

    @pytest.mark.parametrize("answered", ["boot", "boot label:", "boot lab"])
    def test_the_results_stay_while_a_person_types_the_sign(
        self, answered: str
    ) -> None:
        assert to_search("boot label:-", answered, offered) is None

    def test_the_sign_alone_is_no_value(self) -> None:
        assert to_search("boot label:-", None, offered) == "boot"
        assert to_search("label:-", None, offered) == ""

    def test_a_known_label_is_not_the_reason(self) -> None:
        assert nothing_found("walrus label:-manual", offered) == Nothing(
            "No results for walrus with label:-manual.",
            "Remove label:-manual to search all.",
        )

    @pytest.mark.parametrize(
        ("query", "name"),
        [("walrus label:-other", "other"), ("walrus label:-other,-more", "other")],
    )
    def test_an_unknown_label_is_named_without_the_sign(
        self, query: str, name: str
    ) -> None:
        said = Nothing(
            f"No label has the name {name}.",
            "Press Tab after label: to see the names.",
        )
        assert nothing_found(query, offered) == said
        assert why_empty(query, Filters(), offered) == said

    @pytest.mark.parametrize(
        "filters",
        [
            "under:lib label:-other",
            "lang:python label:-other",
            "type:doc label:-other",
            "label:guide,-other",
            "label:-manual label:-other",
        ],
    )
    def test_an_unknown_label_is_no_reason_beside_another_filter(
        self, filters: str
    ) -> None:
        """It removes no file, so a corrected name left the list as empty."""
        typed = parse_query(filters)[1].words()
        said = Nothing(
            f"No results for walrus with {typed}.", f"Remove {typed} to search all."
        )
        assert nothing_found(f"walrus {filters}", offered) == said
        assert why_empty(f"walrus {filters}", Filters(), offered) == said

    def test_a_wrong_name_that_can_empty_the_list_comes_first(self) -> None:
        said = nothing_found("walrus label:-other lang:cobol label:-more", offered)
        assert said.text == "No language has the name cobol."
        said = nothing_found("walrus label:-other,none", offered)
        assert said.text == "No label has the name none."

    def test_a_name_that_nobody_can_check_is_not_refused(self) -> None:
        assert nothing_found("walrus label:-other", unknown) == Nothing(
            "No results for walrus with label:-other.",
            "Remove label:-other to search all.",
        )

    def test_the_step_names_the_filter_as_it_was_given(self) -> None:
        beside = Filters(label=("-other",))
        assert nothing_found("walrus", offered, beside) == Nothing(
            "No label has the name other.",
            "Start a search without label:-other.",
        )


class TestBesideTheResults:
    """A wrong name behind the ``-`` left out nothing, and no front end said so."""

    @pytest.mark.parametrize(
        ("query", "said"),
        [
            ("walrus label:-other", "No label has the name other."),
            # The name of a label is each letter as it is.
            ("walrus label:-guide", "No label has the name guide."),
            (
                "walrus label:guide,-other,-more label:-other",
                "No label has the name other. No label has the name more.",
            ),
        ],
    )
    def test_each_wrong_name_is_said(self, query: str, said: str) -> None:
        assert beside_results(parse_query(query)[1], offered) == said

    @pytest.mark.parametrize(
        "query",
        ["walrus", "walrus label:-Guide,-manual", "walrus label:-", "x lang:cobol"],
    )
    def test_nothing_is_said_of_any_other_filter(self, query: str) -> None:
        assert beside_results(parse_query(query)[1], offered) is None

    def test_a_tree_with_no_label_has_none_of_the_name(self) -> None:
        filters = Filters(label=("-other",))
        assert beside_results(filters, unknown) == "No label has the name other."

    @pytest.mark.parametrize("filters", [Filters(), Filters(label=("other",))])
    def test_a_search_that_leaves_out_no_label_reads_no_names(
        self, filters: Filters
    ) -> None:
        def never(_key: str) -> list[str]:
            raise AssertionError("the names were read")

        assert beside_results(filters, never) is None


class TestTheValuesThatAWindowKeeps:
    """A window asks for the values of a filter at each key, and stays open."""

    def test_a_list_is_read_once(self) -> None:
        read: list[str] = []
        kept: dict = {}

        def values(key: str) -> list[str]:
            read.append(key)
            return offered(key)

        for key in ("under:", "type:", "under:"):
            assert kept_values(kept, key, values) == NAMES[key]
        assert read == ["under:", "type:"]

    def test_the_labels_are_read_each_time(self) -> None:
        """A refresh of another process can bring a new label to a source."""
        names = [["draft"], ["draft", "board"]]
        kept: dict = {}
        found = [kept_values(kept, "label:", lambda _key: names.pop(0)) for _ in "ab"]
        assert found == [["draft"], ["draft", "board"]]
        assert kept == {}

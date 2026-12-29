"""Test the words that the picker, the chat, and the window share."""

from pathlib import Path

import pytest

from ish.application.filters import parse_query
from ish.application.freshness import Freshness, State
from ish.application.ports.daemon import Phase, Problem, ProblemKind, TreeState
from ish.interfaces.python.session import Reach
from ish.interfaces.vocabulary import (
    ASK_KEYS_TERMINAL,
    ASK_KEYS_WINDOW,
    CHAT_HELP,
    SEARCH_PLACEHOLDER,
    ChatAction,
    Index,
    Shared,
    copied,
    copies_the_command,
    counted,
    host_of,
    index_words,
    nothing_to_ask,
    sentence,
    server_name,
    shared_bar,
    side_words,
    state_in_daemon,
    state_of,
)

TREE = Path("/fw")
FAILED = Problem(ProblemKind.OTHER, {"said": "No."})


class TestTheStateOfAnIndex:
    def test_each_state_has_one_text(self) -> None:
        assert [index_words(state) for state in Index] == [
            "opening the index",
            "refreshing",
            "waiting",
            "up to date",
            "indexed",
            "partial",
            "left as it is",
            "no index",
            "index failed",
        ]

    @pytest.mark.parametrize(
        ("state", "shown"),
        [
            (TreeState(TREE, Phase.REFRESHING, problem=FAILED), Index.REFRESHING),
            (TreeState(TREE, Phase.WAITING, checked=5.0), Index.WAITING),
            (TreeState(TREE, checked=5.0, problem=FAILED), Index.FAILED),
            (TreeState(TREE, checked=5.0), Index.UP_TO_DATE),
            (TreeState(TREE), Index.WAITING),
        ],
    )
    def test_an_index_of_the_daemon(self, state: TreeState, shown: Index) -> None:
        assert state_in_daemon(state) is shown

    def test_a_current_index_is_up_to_date(self) -> None:
        assert state_of(Reach()) is Index.UP_TO_DATE

    def test_a_tree_with_no_index_has_none(self) -> None:
        assert state_of(Reach(missing="Run ish index.")) is Index.NO_INDEX

    def test_a_tree_read_through_the_sources_beside_it_is_partial(self) -> None:
        assert state_of(Reach(missing="Run ish index.", beside=True)) is Index.PARTIAL

    def test_an_index_that_ish_must_not_write_is_left(self) -> None:
        assert state_of(Reach(left="why")) is Index.LEFT
        assert state_of(Reach(missing="Run ish index.", left="why")) is Index.NO_INDEX

    @pytest.mark.parametrize(
        ("state", "shown"),
        [
            (State.CURRENT, Index.UP_TO_DATE),
            (State.BEHIND, Index.INDEXED),
            (State.REFRESHING, Index.REFRESHING),
            (State.LEFT, Index.LEFT),
            (State.FAILED, Index.FAILED),
            (State.HELD, Index.WAITING),
        ],
    )
    def test_the_freshness_has_a_word(self, state: State, shown: Index) -> None:
        assert state_of(Reach(freshness=Freshness(state, "why"))) is shown


class TestTheSide:
    def test_a_path_is_this_machine(self) -> None:
        assert host_of("/home/me/tree") is None
        assert side_words(None) == "this machine"

    def test_a_url_names_its_host(self) -> None:
        assert host_of("https://ish.example.com/mcp") == "ish.example.com"
        assert side_words("ish.example.com") == "ish.example.com"

    def test_a_url_with_no_host_names_the_whole_place(self) -> None:
        assert host_of("file:///tree") == "file:///tree"

    def test_a_label_starts_with_a_capital(self) -> None:
        assert sentence("this machine") == "This machine"
        assert sentence("") == ""


class TestTheAskKey:
    def test_a_terminal_and_the_window_each_name_their_own_keys(self) -> None:
        assert ASK_KEYS_TERMINAL == "ctrl+l, alt+enter"
        assert ASK_KEYS_WINDOW == "alt+Enter"

    def test_a_key_bar_shows_the_first_key_that_asks(self) -> None:
        bar = shared_bar({Shared.COPY: "ctrl+y", Shared.ASK: ASK_KEYS_TERMINAL})
        assert bar == [("^y", "copy"), ("^l", "ask")]

    def test_the_notice_names_the_keys_that_ask(self) -> None:
        assert nothing_to_ask("ctrl+l") == (
            "Add words to the query first. ctrl+l asks about them."
        )


class TestTheNameOfAServer:
    def test_a_name_is_the_host_and_the_port(self) -> None:
        assert server_name("https://ish.example.com/mcp") == "ish.example.com"
        assert server_name("http://ish.example.com:8443/mcp") == "ish.example.com:8443"

    def test_a_name_never_holds_the_user_or_the_password(self) -> None:
        assert server_name("https://me:secret@ish.example.com:8443/mcp") == (
            "ish.example.com:8443"
        )

    def test_a_bare_host_is_its_own_name(self) -> None:
        assert server_name("ish.example.com") == "ish.example.com"
        assert server_name("ish.example.com:9000") == "ish.example.com:9000"

    def test_an_address_with_no_host_gives_itself(self) -> None:
        assert server_name("file:///tree") == "file:///tree"

    def test_a_port_that_is_no_number_is_left_out(self) -> None:
        assert server_name("https://ish.example.com:abc/mcp") == "ish.example.com"

    def test_the_side_of_a_place_with_a_port_names_the_port(self) -> None:
        assert host_of("http://ish.example.com:8443/mcp") == "ish.example.com:8443"


class TestEachScreenFollowsTheModule:
    """The texts that name an index state come from the module, not from a literal."""

    def test_the_text_of_a_finished_refresh_follows_the_module(self) -> None:
        from ish.interfaces import conversation

        assert (
            conversation.UP_TO_DATE == f"The index is {index_words(Index.UP_TO_DATE)}."
        )

    def test_the_pill_before_the_first_read_says_what_the_picker_says(self) -> None:
        from ish.interfaces.gui import trees

        assert trees.UNREAD.label == sentence(index_words(Index.OPENING))


class TestTheNameOfAnIpv6Server:
    def test_an_ipv6_host_keeps_its_brackets(self) -> None:
        assert server_name("http://[::1]:8080/mcp") == "[::1]:8080"
        assert server_name("http://[::1]/mcp") == "[::1]"

    def test_two_addresses_never_give_one_name(self) -> None:
        assert server_name("http://[2001:db8::1]:9000/mcp") == "[2001:db8::1]:9000"
        assert server_name("http://[2001:db8::1:9000]/mcp") == "[2001:db8::1:9000]"

    def test_a_side_of_a_place_with_an_ipv6_host_names_the_brackets(self) -> None:
        assert host_of("http://[::1]:8080/mcp") == "[::1]:8080"

    def test_an_address_with_no_host_gives_no_user_part(self) -> None:
        assert server_name("https://me:secret@/mcp") == "https:///mcp"

    def test_an_address_that_cannot_be_read_gives_itself_without_a_user_part(
        self,
    ) -> None:
        assert server_name("http://[::1") == "http://[::1"
        assert server_name("http://me:secret@[::1/mcp") == "http://[::1/mcp"


class TestTheWordsOfAChat:
    def test_each_action_has_a_help_text(self) -> None:
        assert set(CHAT_HELP) == set(ChatAction)

    def test_a_copy_names_what_it_copied(self) -> None:
        assert copied("rows.py:68") == "Copied rows.py:68"


class TestTheEmptyQueryField:
    def test_the_placeholder_narrows_with_words_that_a_query_reads(self) -> None:
        text, filters = parse_query(SEARCH_PLACEHOLDER)
        assert text == "Search, or narrow with"
        assert (filters.lang, filters.type) == (("cpp",), ("doc",))
        assert filters.under == "/src/"


class TestACount:
    @pytest.mark.parametrize(
        ("count", "noun", "text"),
        [
            (0, "result", "0 results"),
            (1, "result", "1 result"),
            (28, "result", "28 results"),
            (11543, "chunk", "11,543 chunks"),
        ],
    )
    def test_it_has_a_noun(self, count: int, noun: str, text: str) -> None:
        assert counted(count, noun) == text


class TestTheCommandOfAText:
    def test_the_words_name_the_key(self) -> None:
        assert copies_the_command("ctrl+y") == "ctrl+y copies the command."

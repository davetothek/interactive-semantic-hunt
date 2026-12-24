"""Test the words that the picker, the chat, and the window share."""

from ish.interfaces.python.session import Reach
from ish.interfaces.vocabulary import (
    ASK_KEYS_TERMINAL,
    ASK_KEYS_WINDOW,
    Index,
    Shared,
    host_of,
    index_words,
    nothing_to_ask,
    sentence,
    shared_bar,
    side_words,
    state_of,
)


class TestTheStateOfAnIndex:
    def test_each_state_has_one_text(self) -> None:
        assert [index_words(state) for state in Index] == [
            "opening the index",
            "refreshing",
            "up to date",
            "partial",
            "no index",
            "index failed",
        ]

    def test_a_current_index_is_up_to_date(self) -> None:
        assert state_of(Reach()) is Index.UP_TO_DATE

    def test_a_tree_with_no_index_has_none(self) -> None:
        assert state_of(Reach(missing="Run ish index.")) is Index.NO_INDEX

    def test_a_tree_read_through_the_sources_beside_it_is_partial(self) -> None:
        assert state_of(Reach(missing="Run ish index.", beside=True)) is Index.PARTIAL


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

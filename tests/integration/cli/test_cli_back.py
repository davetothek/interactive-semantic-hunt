"""Test the search and the chat as they run in turn in one program.

A stand-in for each window makes each choice. The program, the trees, and the
server are the real ones. ``tests/unit/interfaces/tui/test_back.py`` tests the
windows.
"""

import sys
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.interfaces.cli import chat as chat_program
from ish.interfaces.cli import main as main_module
from ish.interfaces.cli.main import main
from ish.interfaces.cli.remote import main as remote_main
from ish.interfaces.places import NOTHING, Carried, Kept, Listed, ToSearch
from ish.interfaces.tui.app import AskThis
from tests.integration.cli.conftest import Served
from tests.integration.cli.test_cli_picker import (
    Act,
    Window,
    to_server,
    to_tree,
    trees,
    windows,
)

__all__ = ["trees", "windows"]

RESET = Chunk(Path("a.md"), "", "section", "markdown", "Reset", 1, 3)
STORED = StoredChat("a", "app", 1.0, 1.0)
FOUND = Listed((Match(RESET, 0.9),), 0, "1 · 8 ms", "")


class Chat(Window):
    """Stand in for the chat. Each window runs the next act."""

    acts: list[Act] = []
    shown: list[Window] = []
    return_code = 0

    def __init__(self, session: Any, **given: Any) -> None:
        super().__init__(session, given["tree"], **given)


@pytest.fixture()
def chats(monkeypatch: pytest.MonkeyPatch) -> type[Chat]:
    monkeypatch.setattr(Chat, "acts", [])
    monkeypatch.setattr(Chat, "shown", [])
    monkeypatch.setattr("ish.interfaces.tui.chat.ChatApp", Chat)
    monkeypatch.setattr(chat_program, "on_a_terminal", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(main_module, "_reached", lambda ish: 0)
    return Chat


def asks(question: str, carried: Carried = NOTHING) -> Act:
    return lambda _window: AskThis(question, carried)


def back(carried: Carried = NOTHING) -> Act:
    return lambda _window: ToSearch(carried)


def quits(code: int = 0) -> Act:
    """End the chat with *code*, as ctrl+c or /quit does."""

    def act(window: Any) -> None:
        window.return_code = code

    return act


def ends(_window: Any) -> None:
    """Leave the picker with no result."""


def keeps(name: str, then: Act) -> Act:
    """Keep a turn of a chat, and go on with *then*."""

    def act(window: Any) -> Any:
        window.given["saved"].add(name)
        return then(window)

    return act


class TestTheWayBack:
    def test_the_picker_comes_back_with_what_it_showed(
        self, trees: Path, windows, chats
    ) -> None:
        searched = Carried(text="reset", found=FOUND, stack_percent=40, normal=True)
        stopped: list[bool] = []

        def last(window: Any) -> None:
            stopped.append(window.given["refresher"]._refresher.stopped)

        windows.acts = [asks("reset", searched), last]
        chats.acts = [back(Carried(theme="nord", options=(("keep_chats", False),)))]
        assert main(["", str(trees / "app"), "-i"]) == 0
        first, second = windows.shown
        # The session and its one refresh stay open for all three windows.
        assert second.session is first.session is chats.shown[0].session
        assert second.given["refresher"] is first.given["refresher"]
        assert chats.shown[0].given["refresher"] is first.given["refresher"]
        assert stopped == [False]
        assert second.root == trees / "app"
        assert second.given["theme"] == "nord"
        options = (("keep_chats", False),)
        expected = replace(searched, theme="nord", options=options)
        assert second.given["carried"] == expected

    def test_each_question_starts_a_new_chat_with_the_draft_of_the_last(
        self, trees: Path, windows, chats
    ) -> None:
        kept: list[Kept] = []

        def talks(window: Any) -> ToSearch:
            kept.append(window.places.kept)
            window.places.keep(Kept(STORED, model="fast"))
            return ToSearch(Carried(text="half a que", large=True))

        first = asks("one", Carried(options=(("tui_keymap", "vim"),)))
        windows.acts = [first, asks("two"), ends]
        chats.acts = [talks, talks]
        assert main(["", str(trees / "app"), "-i"]) == 0
        # The model and the filters of the last chat steer the next one too.
        assert kept == [Kept(), Kept(model="fast")]
        assert [window.given["question"] for window in chats.shown] == ["one", "two"]
        # The first chat gets no words of the picker, and the options of F2.
        assert chats.shown[0].given["carried"].text == ""
        assert chats.shown[0].given["carried"].options == (("tui_keymap", "vim"),)
        assert chats.shown[1].given["carried"].text == "half a que"
        assert chats.shown[1].given["carried"].large

    def test_no_question_goes_back_to_the_chat(
        self, trees: Path, windows, chats
    ) -> None:
        """The picker gives an empty question, and the chat gets no question."""
        kept: list[Kept] = []
        left = Kept(STORED, Filters(type=("doc",)), "fast")

        def talks(window: Any) -> ToSearch:
            kept.append(window.places.kept)
            window.places.keep(left)
            return ToSearch(Carried(text="my draft"))

        windows.acts = [asks(""), ends]
        chats.acts = [talks, talks]
        assert main(["chat", str(trees / "app")]) == 0
        assert kept == [Kept(), left]
        assert [window.given["question"] for window in chats.shown] == ["", ""]
        assert chats.shown[1].given["carried"].text == "my draft"

    def test_ish_chat_opens_the_search_of_its_tree(
        self, trees: Path, windows, chats
    ) -> None:
        """The query is empty, and a draft of the chat is no query."""
        chats.acts = [back(Carried(text="a draft", theme="nord"))]
        windows.acts = [ends]
        assert main(["chat", str(trees / "app")]) == 0
        (picker,) = windows.shown
        assert picker.session is chats.shown[0].session
        assert picker.root == trees / "app"
        assert picker.given["carried"] == Carried(theme="nord")
        assert picker.given["asks"] is True
        assert picker.given["refresher"] is chats.shown[0].given["refresher"]

    def test_the_search_of_another_tree_leaves_the_list_behind(
        self, trees: Path, windows, chats
    ) -> None:
        windows.acts = [asks("reset", Carried(text="reset", found=FOUND)), ends]
        chats.acts = [to_tree(trees / "docs"), back()]
        assert main(["", str(trees / "app"), "-i"]) == 0
        last = windows.shown[-1]
        assert last.session.place == str(trees / "docs")
        assert last.root == trees / "docs"
        assert last.given["carried"].text == "reset"
        assert last.given["carried"].found is None

    def test_a_server_goes_back_to_the_search_of_the_server(
        self, trees: Path, served: Served, windows, chats
    ) -> None:
        searched = Carried(text="reset", found=FOUND)
        windows.acts = [to_server, asks("reset", searched), ends]
        chats.acts = [back()]
        assert main(["", str(trees / "app"), "-i"]) == 0
        last = windows.shown[-1]
        assert last.session.place == served.url
        assert last.given["carried"].found == FOUND
        assert last.given["refresher"] is None

    def test_ish_remote_chat_opens_the_search_of_the_server(
        self, trees: Path, served: Served, windows, chats, monkeypatch
    ) -> None:
        monkeypatch.chdir(trees)
        chats.acts = [back()]
        windows.acts = [ends]
        assert remote_main(["chat", "--url", served.url]) == 0
        (picker,) = windows.shown
        assert picker.session is chats.shown[0].session
        assert picker.session.place == served.url
        assert picker.root == trees
        assert picker.given["refresher"] is None

    def test_the_readers_of_a_window_end_before_its_place_closes(
        self, trees: Path, windows, chats
    ) -> None:
        """A search or an answer can still run when its window ends."""
        joined: list[tuple[str, bool]] = []
        gone = threading.Event()

        class Reader:
            def __init__(self, name: str) -> None:
                self.name = name

            def join(self, *_args: Any) -> None:
                session = windows.shown[0].session
                joined.append((self.name, session.held() >= 0))
                if self.name == "chat":
                    gone.set()

        picker, chat = Reader("picker"), Reader("chat")

        def last(_window: Any) -> None:
            assert gone.wait(10)

        ask = AskThis("one", NOTHING, (picker,))
        windows.acts = [lambda _w: ask, to_tree(trees / "docs"), last]
        chats.acts = [lambda _w: ToSearch(NOTHING, (chat,))]
        assert main(["", str(trees / "app"), "-i"]) == 0
        assert joined == [("picker", True), ("chat", True)]


class TestTheFilters:
    """A filter of the settings narrows the search and the chat alike."""

    def test_it_goes_along_both_ways(self, trees: Path, windows, chats) -> None:
        (trees / "app" / "ish.toml").write_text('type = ["doc"]\nunder = "sub"\n')
        held: list[tuple] = []

        def look(window: Any) -> None:
            own = window.session.settings
            held.append((own.type, own.label, own.under))

        def picker(window: Any) -> AskThis:
            look(window)
            return AskThis("reset")

        def chat(window: Any) -> ToSearch:
            look(window)
            held.append(tuple(window.given["narrowing"]["type"]))
            held.append(window.given["narrowing"]["under"])
            return ToSearch()

        windows.acts = [picker, look]
        chats.acts = [chat]
        assert main(["", str(trees / "app"), "-i"]) == 0
        searched = (("doc",), (), "sub")
        assert held == [searched, ((), (), ""), ("doc",), "sub", searched]

    LINE = ("--type", "code", "--under", "docs", "--lang", "cpp", "--label", "a,b")

    @pytest.mark.parametrize(
        ("line", "query"),
        [
            (LINE, "lang:cpp type:code label:a,b under:docs "),
            ((), ""),
            # A query splits its words at each space, so it cannot hold this one.
            (("--under", "my docs"), ""),
        ],
    )
    def test_those_of_a_line_for_a_server_start_its_search(
        self, trees: Path, served: Served, windows, chats, line, query: str
    ) -> None:
        """The person sees them in the query, and can take them out."""
        typed = Carried(text="type:doc reset")
        windows.acts = [asks("type:doc reset", typed), ends]
        chats.acts = [back(), back()]
        assert remote_main(["chat", "--url", served.url, *line]) == 0
        first, second = windows.shown
        assert first.given["carried"].text == query
        assert second.given["carried"].text == "type:doc reset"

    def test_those_of_a_server_stay_out_of_the_search_of_a_tree(
        self, trees: Path, served: Served, windows, chats
    ) -> None:
        chats.acts = [to_tree(trees / "docs"), back()]
        windows.acts = [ends]
        assert remote_main(["chat", "--url", served.url, "--type", "code"]) == 0
        (picker,) = windows.shown
        assert picker.session.place == str(trees / "docs")
        assert picker.given["carried"].text == ""


class TestTheEndOfTheProgram:
    @pytest.mark.parametrize("code", [0, 130])
    def test_the_chat_gives_its_code(
        self, trees: Path, windows, chats, code: int
    ) -> None:
        windows.acts = [asks("one"), asks("two")]
        chats.acts = [back(), quits(code)]
        assert main(["", str(trees / "app"), "-i"]) == code

    def test_a_result_after_the_way_back_goes_to_stdout(
        self, trees: Path, windows, chats, capsys
    ) -> None:
        chunk = Chunk(trees / "app" / "app.md", "", "section", "markdown", "T", 3, 3)
        windows.acts = [asks("one"), lambda _window: (chunk, 0.9)]
        chats.acts = [back()]
        assert main(["", str(trees / "app"), "-i"]) == 0
        assert capsys.readouterr().out == "app/app.md:3\n"

    @pytest.mark.parametrize(("reached", "code"), [(1, 1), (3, 3)])
    def test_a_tree_with_no_index_gives_the_code_of_ish_ask(
        self, trees: Path, windows, chats, monkeypatch, reached: int, code: int
    ) -> None:
        monkeypatch.setattr(main_module, "_reached", lambda ish: reached)
        chats.acts = [quits()]
        assert main(["chat", str(trees / "app")]) == code
        assert len(chats.shown) == (0 if code == 1 else 1)

    def test_the_search_after_a_chat_of_the_sources_alone_fills_the_index(
        self, trees: Path, windows, chats, monkeypatch
    ) -> None:
        """The chat builds no index of the tree, and the picker does as ``ish -i``."""
        monkeypatch.setattr(main_module, "_reached", lambda ish: 3)
        chats.acts = [back()]
        windows.acts = [ends]
        assert main(["chat", str(trees / "app")]) == 0
        assert chats.shown[0].given["refresher"] is None
        assert windows.shown[0].given["refresher"] is not None

    @pytest.mark.parametrize("last", ["chat", "picker"])
    def test_the_lines_that_go_on_later_come_once_at_the_end(
        self, trees: Path, windows, chats, capsys, monkeypatch, last: str
    ) -> None:
        monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
        windows.acts = [asks("one"), asks("two"), ends]
        elsewhere = keeps("a", to_tree(trees / "docs"))
        final = back() if last == "picker" else quits()
        chats.acts = [keeps("a", back()), elsewhere, keeps("b", final)]
        assert main(["", str(trees / "app"), "-i", "--color", "never"]) == 0
        said = [s for s in capsys.readouterr().err.splitlines() if "later" in s]
        assert said == [
            "Continue later: ish chat --continue app",
            "Continue later: ish chat --continue docs",
        ]


class TestTheLineChat:
    """A pipe has no window to go back to."""

    def test_search_says_how_to_get_one(
        self, trees: Path, windows, monkeypatch, capsys
    ) -> None:
        from ish import bootstrap
        from tests.integration.cli.test_cli_ask import FakeModel

        monkeypatch.setattr(
            bootstrap, "build_language_model", lambda settings, **_: FakeModel()
        )
        monkeypatch.setattr(main_module, "_reached", lambda ish: 0)
        typed = ["/search"]
        monkeypatch.setattr(
            "builtins.input",
            lambda prompt: typed.pop(0) if typed else (_ for _ in ()).throw(EOFError()),
        )
        assert main(["chat", str(trees / "app")]) == 0
        said = capsys.readouterr().err
        assert "The search needs a terminal. Run ish -i there.\n" in said
        assert windows.shown == []


def test_a_kept_chat_of_the_last_question_goes_on_with_continue(
    trees: Path, windows, chats, monkeypatch
) -> None:
    """``--continue`` is for the first chat of the line alone."""
    stored = StoredChat("a", "one", str(trees / "app"), 1.0, 1.0, ())
    monkeypatch.setattr("ish.interfaces.chat_log.last", lambda _session: stored)
    chats.acts = [back(), quits()]
    windows.acts = [asks("two")]
    assert main(["chat", "--continue", str(trees / "app")]) == 0
    assert [window.given["resumed"] for window in chats.shown] == [stored, None]

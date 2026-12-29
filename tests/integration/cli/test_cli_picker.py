"""Test `ish -i` when the person goes to another tree or to the server.

A stand-in for the window makes each choice, so the program, the trees,
and the server are the real ones.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ish import bootstrap
from ish.domain.chunk import Chunk
from ish.interfaces.cli import chat as chat_program
from ish.interfaces.cli import main as main_module
from ish.interfaces.cli import terminal
from ish.interfaces.cli.main import main
from ish.interfaces.places import NOTHING, Place, Switch
from ish.interfaces.tui.app import AskThis
from tests.integration.cli.conftest import Served
from tests.integration.cli.test_cli_ask import FakeEmbedder

Act = Callable[[Any], Any]


class Window:
    """Stand in for the picker. Each window runs the next act."""

    acts: list[Act] = []
    shown: list["Window"] = []
    theme_failure = ""

    def __init__(self, session: Any, root: Path, **given: Any) -> None:
        self.session = session
        self.root = root
        self.given = given
        self.places = given["places"]
        self.theme = given["theme"]
        self.shown.append(self)

    def run(self) -> Any:
        return self.acts[len(self.shown) - 1](self)


@pytest.fixture()
def windows(monkeypatch: pytest.MonkeyPatch) -> type[Window]:
    monkeypatch.setattr(Window, "acts", [])
    monkeypatch.setattr(Window, "shown", [])
    monkeypatch.setattr("ish.interfaces.tui.app.IshApp", Window)
    monkeypatch.setattr(main_module, "_sync_terminal_size", lambda: None)
    return Window


@pytest.fixture()
def trees(served: Served, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a directory with two trees, beside the server."""
    monkeypatch.setattr(bootstrap, "build_embedder", lambda settings: FakeEmbedder())
    for name in ("app", "docs"):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.md").write_text(f"# The {name} title\n\nText.\n")
    return tmp_path


def to_tree(path: Path) -> Act:
    return lambda window: Switch(window.places.open(Place(str(path))), NOTHING)


def to_server(window: Window) -> Switch:
    return Switch(window.places.open(window.places.other), NOTHING)


def pick(window: Window) -> tuple[Chunk, float]:
    """Choose the best result for ``watchdog`` on the server."""
    (best, *_others) = window.session.find("watchdog", 5)
    return best.chunk, best.score


def picked(chunk: Chunk) -> Act:
    return lambda _window: (chunk, 0.9)


class TestTheSelectionOfTheLastPlace:
    def test_a_result_of_another_tree_prints_its_path(
        self, trees: Path, windows, capsys
    ) -> None:
        chunk = Chunk(
            path=trees / "docs" / "docs.md",
            text="",
            kind="section",
            language="markdown",
            symbol="The docs title",
            start_line=1,
            end_line=3,
        )
        (trees / "docs" / "ish.toml").write_text("tui_limit = 7\n")
        windows.acts = [to_tree(trees / "docs"), picked(chunk)]
        assert main(["", str(trees / "app"), "-i"]) == 0
        assert capsys.readouterr().out == "docs/docs.md:1\n"
        first, second = windows.shown
        assert first.root == trees / "app"
        assert second.root == trees / "docs"
        assert second.given["limit"] == 7
        assert first.given["limit"] != 7

    def test_a_result_of_the_server_prints_a_copy_that_opens(
        self, trees: Path, served: Served, windows, capsys
    ) -> None:
        """The path on the server names no file here, so `nvim $(ish -i)` fails."""
        windows.acts = [to_server, pick]
        assert main(["", str(trees / "app"), "-i"]) == 0
        path, line = capsys.readouterr().out.strip().rsplit(":", 1)
        assert "The watchdog resets the board." in Path(path).read_text()
        assert line == "1"
        assert Path(path).name.startswith("boot")
        assert windows.shown[1].root == trees

    def test_a_result_with_no_text_fails_and_prints_nothing(
        self, trees: Path, windows, capsys, monkeypatch
    ) -> None:
        from ish.interfaces.copies import NO_TEXT, Opening
        from ish.interfaces.python.remote import RemoteIsh

        monkeypatch.setattr(
            RemoteIsh, "opening", lambda *_args, **_given: Opening(missing=NO_TEXT)
        )
        windows.acts = [to_server, pick]
        assert main(["", str(trees / "app"), "-i"]) == 1
        said = capsys.readouterr()
        assert said.out == ""
        assert NO_TEXT in said.err

    def test_a_copy_of_some_lines_says_so_on_stderr(
        self, trees: Path, windows, capsys, monkeypatch
    ) -> None:
        from ish.interfaces.copies import Opening
        from ish.interfaces.python.remote import RemoteIsh

        note = "Only lines 1-3 of boot.md open."
        found = Opening(trees / "copy.md", 1, note=note)
        monkeypatch.setattr(RemoteIsh, "opening", lambda *_args, **_given: found)
        windows.acts = [to_server, pick]
        monkeypatch.setattr("sys.stderr.isatty", lambda: True)
        assert main(["", str(trees / "app"), "-i", "--color", "never"]) == 0
        said = capsys.readouterr()
        assert said.out == f"{trees / 'copy.md'}:1\n"
        assert note in said.err


class TestAQuestionFromTheLastPlace:
    @pytest.fixture()
    def chats(self, monkeypatch) -> list[tuple[Any, dict]]:
        """Record each chat that the program starts, in place of its window."""
        seen: list[tuple[Any, dict]] = []

        def run(session: Any, _settings: Any, **given: Any) -> int:
            seen.append((session, given))
            return 0

        monkeypatch.setattr(chat_program, "run", run)
        monkeypatch.setattr(main_module, "_reached", lambda ish: 0)
        return seen

    def test_another_tree_answers_it(self, trees: Path, windows, chats) -> None:
        windows.acts = [to_tree(trees / "docs"), lambda _window: AskThis("what is it?")]
        assert main(["", str(trees / "app"), "-i"]) == 0
        ((session, given),) = chats
        assert session.place == str(trees / "docs")
        assert given["question"] == "what is it?"

    @pytest.mark.parametrize("name", ["app", "docs"])
    def test_the_chat_refreshes_its_tree_after_a_refresh_of_the_line(
        self, trees: Path, windows, chats, name: str
    ) -> None:
        """A file can come while the picker is open, on the tree of the line too."""
        for tree in ("app", "docs"):
            assert main(["index", str(trees / tree)]) == 0
        goes = [] if name == "app" else [to_tree(trees / name)]
        windows.acts = [*goes, lambda _window: AskThis("what is it?")]
        assert main(["", str(trees / "app"), "-i", "--refresh"]) == 0
        ((session, _given),) = chats
        held = session.held()
        (trees / name / "new.md").write_text("# One more title\n\nText.\n")
        assert session.refresh() == held + 1

    @pytest.mark.parametrize("name", ["app", "docs"])
    def test_no_flag_divides_the_index_that_the_chat_refreshes(
        self, trees: Path, windows, chats, name: str
    ) -> None:
        """The line says that the flag does not change a stored index."""
        for tree in ("app", "docs"):
            titles = "".join(f"# Title {n}\n\nText.\n\n" for n in range(3))
            (trees / tree / "many.md").write_text(titles)
            assert main(["index", str(trees / tree)]) == 0
        picked_in: list[Any] = []

        def ask(window: Window) -> AskThis:
            # The picker refreshes its tree on a thread. Do it here.
            window.session.refresh()
            picked_in.append(window.session.held())
            return AskThis("what is it?")

        windows.acts = [*([] if name == "app" else [to_tree(trees / name)]), ask]
        line = ["", str(trees / "app"), "-i", "--refresh", "--max-chunks", "2"]
        assert main(line) == 0
        ((session, _given),) = chats
        assert picked_in == [4]
        assert session.refresh() == 4

    def test_the_server_answers_it(
        self, trees: Path, served: Served, windows, chats
    ) -> None:
        windows.acts = [to_server, lambda _window: AskThis("what is it?")]
        assert main(["", str(trees / "app"), "-i"]) == 0
        ((session, given),) = chats
        assert session.place == served.url
        assert given["question"] == "what is it?"
        assert given["where"] == "server"

    @pytest.mark.parametrize("flags", [[], ["--no-cache"]])
    def test_the_chat_keeps_the_session_and_the_refresh_of_the_picker(
        self, trees: Path, windows, monkeypatch, flags: list[str]
    ) -> None:
        """One refresh fills the index, for both windows."""
        seen: list[tuple[Any, Any, bool]] = []

        def run(session: Any, _settings: Any, **given: Any) -> int:
            refresh = given["refresher"]
            seen.append((session, refresh, refresh._refresher.stopped))
            return 0

        monkeypatch.setattr(chat_program, "run", run)
        monkeypatch.setattr(main_module, "_reached", lambda ish: 0)
        windows.acts = [to_tree(trees / "docs"), lambda _window: AskThis("what is it?")]
        assert main(["", str(trees / "app"), "-i", *flags]) == 0
        last = windows.shown[-1]
        assert seen == [(last.session, last.given["refresher"], False)]


class TestTheThemeOfTheStart:
    """The picker and the chat take the theme that fits what the terminal said."""

    @pytest.mark.parametrize(
        ("reply", "config", "theme"),
        [
            ("\x1b]11;rgb:1d1d/2020/2121\x1b\\", "", "ish-ink"),
            ("\x1b]11;rgb:fdfd/f6f6/e3e3\x1b\\", "", "ish-paper"),
            (None, "", "ansi-dark"),
            ("\x1b]11;rgb:1d1d/2020/2121\x1b\\", "ansi-light", "ansi-light"),
        ],
    )
    def test_both_windows_start_in_it(
        self,
        trees: Path,
        windows,
        monkeypatch: pytest.MonkeyPatch,
        reply: str | None,
        config: str,
        theme: str,
    ) -> None:
        monkeypatch.setenv("TERM", "xterm-256color")
        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.delenv("COLORFGBG", raising=False)
        monkeypatch.setattr(terminal, "background_reply", lambda: reply)
        (trees / "app" / "ish.toml").write_text(f"tui_theme = {config!r}\n")
        windows.acts = [lambda _window: None]
        assert main(["", str(trees / "app"), "-i"]) == 0
        assert windows.shown[0].given["theme"] == theme

        given: list[str] = []

        class Chat:
            theme_failure = ""
            return_code = 0

            def __init__(self, _session: Any, **options: Any) -> None:
                given.append(options["theme"])

            def run(self) -> None:
                return None

        monkeypatch.setattr("ish.interfaces.tui.chat.ChatApp", Chat)
        session = windows.shown[0].session
        assert chat_program.in_a_window(session, brief=False) == 0
        assert given == [theme]

    @pytest.mark.parametrize("side", ["tree", "server"])
    @pytest.mark.parametrize("stepped", ["", "nord"])
    def test_the_chat_of_a_picker_keeps_its_theme(
        self, trees: Path, windows, monkeypatch, side: str, stepped: str
    ) -> None:
        """A second question to the terminal can get another answer, or none."""
        from ish.interfaces.cli import terminal

        replies = ["\x1b]11;rgb:1d1d/2020/2121\x1b\\"]
        monkeypatch.setattr(
            terminal, "background_reply", lambda: replies.pop() if replies else None
        )
        monkeypatch.setenv("TERM", "xterm-256color")
        monkeypatch.delenv("NO_COLOR", raising=False)

        def ask(window: Window) -> AskThis:
            # ctrl+t steps the theme of the window that shows.
            window.theme = stepped or window.theme
            return AskThis("what is it?")

        chats: list[dict[str, Any]] = []

        class Chat:
            theme_failure = ""
            return_code = 0

            def __init__(self, _session: Any, **given: Any) -> None:
                chats.append(given)

            def run(self) -> None:
                return None

        monkeypatch.setattr("ish.interfaces.tui.chat.ChatApp", Chat)
        monkeypatch.setattr(chat_program, "on_a_terminal", lambda: True)
        monkeypatch.setattr(main_module, "_reached", lambda ish: 0)
        windows.acts = [*([to_server] if side == "server" else []), ask]
        assert main(["", str(trees / "app"), "-i"]) == 0
        assert [given["theme"] for given in chats] == [stepped or "ish-ink"]

"""Test the way from one tree or side to the next in the windows of a terminal.

Each test runs the loop of a program, ``in_turn()``, with a real window
for each place. An act drives one window through the pilot of Textual.
"""

import threading
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Input, OptionList, Static

from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat
from ish.application.ports.chunk_source import ChunkSourceError
from ish.interfaces import refresher
from ish.interfaces.format import cell_width
from ish.interfaces.places import (
    NO_SERVER,
    NO_TREE,
    ONE_PLACE,
    Carried,
    Known,
    Opened,
    Place,
    Places,
    Refresh,
    in_turn,
    recent,
    remember,
)
from ish.interfaces.python.session import Reach
from ish.interfaces.tui.chat import WAIT, ChatApp
from ish.interfaces.tui.frame import StatusLine
from ish.interfaces.tui.screens import ConfirmScreen, PlacesScreen
from tests.unit.interfaces.tui.fakes import Session, _until, ask, lines, replies

URL = "https://me:secret@ish.example.com:8443/mcp?token=abc"
HOST = "ish.example.com:8443"

Act = Callable[[Any, Any], Awaitable[None]]


@pytest.fixture(autouse=True)
def uncapped(monkeypatch) -> None:
    """Load no numpy for a refresh."""
    monkeypatch.setattr(refresher, "cap_blas_threads", lambda: None)


class Store:
    """Keep the chats of a test in memory."""

    def __init__(self) -> None:
        self.kept: dict[str, StoredChat] = {}

    def save(self, chat: StoredChat) -> None:
        self.kept[chat.id] = chat

    def load(self, chat_id: str) -> StoredChat | None:
        return self.kept.get(chat_id)

    def chats(self) -> list[StoredChat]:
        return list(self.kept.values())


class Here(Session):
    """A tree of this machine, which records its refresh and its close."""

    def __init__(self, path: Path, store: Store | None = None) -> None:
        super().__init__()
        self.place = str(path)
        self.store = store
        self.settings = replace(self.settings, keep_chats=store is not None)
        self.done: list[str] = []
        # Set when a refresh may end, and when a reply may come.
        self.fresh = threading.Event()
        self.fresh.set()
        self.answer = threading.Event()
        self.answer.set()

    refresh_waits = False

    def hang_up(self) -> None:
        """Hold no call of a daemon."""

    def chat_store(self) -> Any:
        return self.store

    def refresh_pending(self) -> ExitStack:
        return ExitStack()

    def refresh(self, _on_progress: object) -> int:
        self.done.append("refresh")
        assert self.fresh.wait(10)
        self.done.append("refreshed")
        return 1

    def held(self) -> int:
        return 1

    def warm(self) -> None:
        pass

    def ask(self, question: str, **kw: Any) -> Any:
        assert self.answer.wait(10)
        assert "closed" not in self.done, "a closed session answers no question"
        return super().ask(question, **kw)

    def close(self) -> None:
        self.done.append("closed")


class There(Here):
    """The server, which answers its first request when a test says so."""

    def __init__(self, store: Store | None = None) -> None:
        super().__init__(Path("/"), store)
        self.place = URL
        self.remote = True
        self.requests: list[str] = []
        self.refusal: Exception | None = None

    def read(self, tool: str, _arguments: dict) -> str:
        self.requests.append(tool)
        assert self.answer.wait(10)
        if self.refusal is not None:
            raise self.refusal
        return "{}"


class Machine:
    """The trees and the server that a program can open, and the windows it showed."""

    def __init__(
        self, tmp_path: Path, *, keep: bool = True, remote: str = URL, side: str = "app"
    ) -> None:
        self.store = Store() if keep else None
        self.trees: dict[str, Here] = {}
        for name in ("app", "docs", "old"):
            (tmp_path / name).mkdir()
            self.trees[name] = Here(tmp_path / name, self.store)
        self.root = tmp_path
        self.server = There(self.store)
        self.failure: Exception | None = None
        # What one tree waits for, and what it fails with, apart from the others.
        self.gates: dict[str, threading.Event] = {}
        self.failures: dict[str, Exception] = {}
        self.known = Known()
        # Each tree that a program opened, in order.
        self.opened: list[str] = []
        self.gate = threading.Event()
        self.gate.set()
        self.shown: list[Any] = []
        first = self.tree(self.trees[side]) if side else Opened(self.server)
        self.places = Places(
            first,
            open_tree=self.open_tree,
            open_server=lambda _url: Opened(self.server),
            remote=remote,
            known=lambda: self.known,
        )

    def tree(self, session: Here) -> Opened:
        return Opened(session, refresh=Refresh(session))

    def open_tree(self, path: Path) -> Opened:
        self.opened.append(path.name)
        assert self.gates.get(path.name, self.gate).wait(10)
        failure = self.failures.get(path.name, self.failure)
        if failure is not None:
            raise failure
        return self.tree(self.trees[path.name])

    def path(self, name: str) -> Place:
        return Place(str(self.root / name))

    def chat(self, carried: Carried) -> ChatApp:
        shown = self.places.shown
        return ChatApp(
            shown.session,
            places=self.places,
            carried=carried,
            refresher=shown.refresh,
        )

    def run(self, *acts: Act, size: tuple[int, int] = (100, 30)) -> Any:
        """Run one window for each act of *acts*, and return the value of the last."""

        def one(carried: Carried) -> Any:
            app = self.chat(carried)
            act = acts[len(self.shown)]
            self.shown.append(app)
            return driven(app, act, size)

        result = in_turn(self.places, one)
        assert len(self.shown) == len(acts), "each act ran"
        return result


def driven(app: Any, act: Act, size: tuple[int, int]) -> Any:
    """Run *app* while *act* drives it, and return its value.

    Textual ends the app when an act fails, and keeps the reason to
    itself. Raise it here, so a failed assertion fails the test.
    """
    failed: list[BaseException] = []

    async def drive(pilot: Any) -> None:
        await pilot.pause()
        try:
            await act(app, pilot)
        except BaseException as exc:
            failed.append(exc)
            raise

    result = app.run(headless=True, size=size, auto_pilot=drive)
    if failed:
        raise failed[0]
    return result


def status(app: Any) -> str:
    return app.query_one(StatusLine).render().plain


def told(app: Any) -> list[str]:
    return [str(note.message) for note in app._notifications]


def field(app: Any) -> Input:
    return app.query_one(app.FIELD, Input)


async def line(app: Any, pilot: Any, text: str) -> None:
    """Write *text* in the field, and press Enter."""
    field(app).value = text
    await pilot.press("enter")


async def over(app: Any) -> None:
    """Wait until the window ends."""
    await _until(lambda: app._exit)


async def leave(app: Any, _pilot: Any) -> None:
    app.exit()


def rows(app: Any) -> list[str]:
    """Return each row of the list of the places, its spaces folded."""
    listed = app.screen.query_one(OptionList)
    options = (listed.get_option_at_index(i) for i in range(listed.option_count))
    return [" ".join(str(option.prompt).split()) for option in options]


class TestTheListOfThePlaces:
    """``ctrl+r`` lists the trees and the server, and marks the open place."""

    @pytest.mark.parametrize("keymap", ["standard", "vim"])
    def test_ctrl_r_opens_it_under_both_keymaps(self, tmp_path, keymap) -> None:
        machine = Machine(tmp_path)
        app_tree = machine.trees["app"]
        app_tree.settings = replace(app_tree.settings, tui_keymap=keymap)
        remember(str(tmp_path / "docs"))
        remember(str(tmp_path / "old"))
        (tmp_path / "old").rmdir()

        async def act(app: Any, pilot: Any) -> None:
            if keymap == "vim":
                await pilot.press("escape")
                assert app.modes.normal
            await pilot.press("ctrl+r")
            await pilot.pause()
            assert isinstance(app.screen, PlacesScreen)
            assert app.screen.query_one(OptionList).highlighted == 0
            await _until(lambda: "Folder is gone" in rows(app)[1])
            found = rows(app)
            assert found[0].startswith("app This machine")
            assert found[0].endswith("open")
            assert found[1].startswith("old This machine")
            assert found[2].startswith("docs This machine")
            assert found[3] == f"{HOST} Team server · not signed in"
            await pilot.press("j", "ctrl+j", "k", "ctrl+k", "down", "up", "k")
            assert app.screen.query_one(OptionList).highlighted == 0
            await pilot.press("q")
            assert not isinstance(app.screen, PlacesScreen)
            assert "^r tree" in str(app.query_one("#keys", Static).content)
            app.exit()

        machine.run(act)

    def test_a_name_of_wide_characters_keeps_the_columns(self, tmp_path) -> None:
        """A CJK character takes two cells, so its length is not its width."""
        machine = Machine(tmp_path)
        (tmp_path / "日本語の資料").mkdir()
        remember(str(tmp_path / "日本語の資料"))

        async def act(app: Any, pilot: Any) -> None:
            await pilot.press("ctrl+r")
            await pilot.pause()
            listed = app.screen.query_one(OptionList)
            shown = [str(listed.get_option_at_index(at).prompt) for at in range(2)]
            columns = [cell_width(one[: one.index("This machine")]) for one in shown]
            assert "日本語の資料" in shown[1]
            assert columns[0] == columns[1]
            app.exit()

        machine.run(act)

    def test_enter_opens_the_marked_tree(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        remember(str(tmp_path / "docs"))

        async def first(app: Any, pilot: Any) -> None:
            await pilot.press("ctrl+r")
            await pilot.pause()
            await pilot.press("down", "enter")
            await over(app)

        async def second(app: Any, pilot: Any) -> None:
            assert "ish chat  docs  a new chat" in status(app)
            app.exit()

        machine.run(first, second)
        assert recent()[0] == str(tmp_path / "docs")

    def test_a_folder_that_is_gone_keeps_the_list_open(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        remember(str(tmp_path / "old"))
        (tmp_path / "old").rmdir()

        async def act(app: Any, pilot: Any) -> None:
            await pilot.press("ctrl+r")
            await pilot.pause()
            await pilot.press("down", "enter")
            assert isinstance(app.screen, PlacesScreen)
            assert told(app)[-1] == f"{tmp_path / 'old'} is no folder."
            app.exit()

        machine.run(act)
        assert machine.opened == []

    def test_a_long_folder_hides_no_state_at_80_columns(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        gone = tmp_path / ("a-long-folder-name/" * 4) / "old"
        remember(str(gone))

        async def act(app: Any, pilot: Any) -> None:
            await pilot.press("ctrl+r")
            await _until(lambda: "gone" in " ".join(rows(app)))
            row = rows(app)[1]
            assert row.endswith("· Folder is gone")
            assert "a-long-folder-name" in row
            listed = app.screen.query_one(OptionList)
            assert (
                max(o.prompt.cell_length for o in listed.options) <= listed.size.width
            )
            app.exit()

        machine.run(act, size=(80, 30))

    def test_it_says_why_a_tree_of_the_service_is_missing(self, tmp_path) -> None:
        machine = Machine(tmp_path, remote="")
        machine.known = Known(unread="The list has no tree of watch_trees: [bad]")

        async def act(app: Any, pilot: Any) -> None:
            await pilot.press("ctrl+r")
            await pilot.pause()
            assert len(rows(app)) == 1
            below = str(app.screen.query_one("#no-server").render())
            assert below == f"{machine.known.unread}\n{NO_SERVER}"
            app.exit()

        machine.run(act)

    def test_tree_with_no_path_opens_it_in_the_chat(self, tmp_path) -> None:
        machine = Machine(tmp_path)

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, "/tree")
            await pilot.pause()
            assert isinstance(app.screen, PlacesScreen)
            assert field(app).value == ""
            app.exit()

        machine.run(act)

    def test_a_window_with_one_place_has_no_list(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        app = ChatApp(machine.trees["app"])

        async def act(app: Any, pilot: Any) -> None:
            await pilot.press("ctrl+r")
            assert not isinstance(app.screen, PlacesScreen)
            for typed in ("/tree", "/server"):
                await line(app, pilot, typed)
                assert told(app)[-1] == ONE_PLACE
            assert "^r" not in str(app.query_one("#keys", Static).content)
            app.exit()

        driven(app, act, (80, 24))


class TestToTheServerAndBack:
    """Case 1: the other side shows, and the chat of each side stays."""

    def test_the_chat_waits_on_each_side(self, tmp_path) -> None:
        machine = Machine(tmp_path)

        async def first(app: Any, pilot: Any) -> None:
            await ask(app, pilot, "what resets the board?", 1)
            app.conversation.steer("/model", "haiku")
            app.conversation.steer("/type", "doc")
            field(app).value = "half a question"
            await pilot.press("ctrl+r")
            await pilot.pause()
            await pilot.press("ctrl+r")
            await over(app)

        async def second(app: Any, pilot: Any) -> None:
            assert field(app).value == "half a question"
            assert app.query_one(".field").has_class("server")
            assert f"{HOST} · " in status(app)
            assert "me:secret" not in status(app)
            assert told(app) == [
                f"Reading {HOST}. The chat of app is kept: ctrl+l lists it there."
            ]
            assert app.conversation.chat.model == ""
            assert app.conversation.chat.filters == Filters()
            await ask(app, pilot, "and the server?", 1)
            await line(app, pilot, f"/tree {tmp_path / 'app'}")
            await over(app)

        async def third(app: Any, pilot: Any) -> None:
            assert [r.endswith("resets the board. [1]") for r in replies(app)] == [True]
            assert "what resets the board?" in " ".join(lines(app, ".question"))
            assert app.conversation.chat.model == "haiku"
            assert app.conversation.chat.filters == Filters(type=("doc",))
            assert not app.query_one(".field").has_class("server")
            await line(app, pilot, "/server")
            await over(app)

        async def fourth(app: Any, pilot: Any) -> None:
            assert "and the server?" in " ".join(lines(app, ".question"))
            app.exit()

        machine.run(first, second, third, fourth)
        assert machine.server.requests == ["index_status"] * 2
        assert machine.opened == []
        assert "closed" not in machine.trees["app"].done

    def test_a_key_after_the_switch_adds_to_the_typed_text(self, tmp_path) -> None:
        """A field that selects its text on focus loses it to the next key."""
        machine = Machine(tmp_path)

        async def first(app: Any, pilot: Any) -> None:
            field(app).value = "half"
            field(app).cursor_position = 4
            await pilot.press("ctrl+r")
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()
            await pilot.press("!")
            assert field(app).value == "half!"
            await pilot.press("ctrl+r")
            await pilot.pause()
            await pilot.press("ctrl+r")
            await over(app)

        async def second(app: Any, pilot: Any) -> None:
            await pilot.pause()
            await pilot.press("?")
            assert field(app).value == "half!?"
            app.exit()

        machine.run(first, second)

    def test_a_chat_that_went_on_twice_loses_no_turn(self, tmp_path) -> None:
        """The second way back has no new turn, and the kept turns still show."""
        machine = Machine(tmp_path)

        async def first(app: Any, pilot: Any) -> None:
            await ask(app, pilot, "what resets the board?", 1)
            await line(app, pilot, "/server")
            await over(app)

        async def across(app: Any, pilot: Any) -> None:
            app.go_across()
            await over(app)

        async def last(app: Any, _pilot: Any) -> None:
            assert len(replies(app)) == 1
            app.exit()

        machine.run(first, across, across, across, last)

    def test_the_theme_and_the_panes_go_along(self, tmp_path) -> None:
        machine = Machine(tmp_path)

        async def first(app: Any, pilot: Any) -> None:
            app.theme = "ish-paper"
            app.side_percent, app.list_lines, app.grown = 55, 9, True
            app.stack_percent, app.short_lines = 45, 4
            await line(app, pilot, "/server")
            await over(app)

        async def second(app: Any, _pilot: Any) -> None:
            assert app.theme == "ish-paper"
            assert (app.side_percent, app.list_lines, app.grown) == (55, 9, True)
            assert (app.stack_percent, app.short_lines) == (45, 4)
            assert told(app) == [f"Reading {HOST}."]
            app.exit()

        machine.run(first, second)


class TestAnotherTree:
    """Case 2: the new tree opens first, and then the old one closes."""

    def test_the_old_tree_closes_after_its_refresh_and_its_worker(
        self, tmp_path
    ) -> None:
        machine = Machine(tmp_path)
        old = machine.trees["app"]
        old.fresh.clear()

        async def first(app: Any, pilot: Any) -> None:
            await _until(lambda: "refresh" in old.done)
            await line(app, pilot, f"/tree {tmp_path / 'docs'}")
            await over(app)

        async def second(app: Any, _pilot: Any) -> None:
            assert "closed" not in old.done
            old.fresh.set()
            await _until(lambda: "closed" in old.done)
            await _until(lambda: "refreshed" in machine.trees["docs"].done)
            app.exit()

        machine.run(first, second)
        assert old.done == ["refresh", "refreshed", "closed"]
        assert "closed" not in machine.trees["docs"].done

    def test_a_late_event_of_the_old_refresh_reaches_no_window(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        old = machine.trees["app"]
        old.fresh.clear()
        old.reached = Reach(missing="The tree of app has no index.")

        async def first(app: Any, pilot: Any) -> None:
            await line(app, pilot, f"/tree {tmp_path / 'docs'}")
            await over(app)

        async def second(app: Any, pilot: Any) -> None:
            await _until(lambda: "up to date" in status(app))
            old.fresh.set()
            await _until(lambda: "closed" in old.done)
            await pilot.pause()
            assert "up to date" in status(app)
            assert told(app) == ["Reading docs."]
            app.exit()

        machine.run(first, second)

    def test_a_tree_with_no_index_opens_and_says_so(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        missing = "docs has no index. Build one with: ish index docs"
        machine.trees["docs"].reached = Reach(missing=missing)

        async def first(app: Any, pilot: Any) -> None:
            await line(app, pilot, f"/tree {tmp_path / 'docs'}")
            await over(app)

        async def second(app: Any, _pilot: Any) -> None:
            await _until(lambda: missing in told(app))
            assert "no index" in status(app)
            app.exit()

        machine.run(first, second)

    def test_a_tree_that_does_not_open_changes_nothing(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        machine.failure = ValueError("the config is [bold]broken\x1b[31m")

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, f"/tree {tmp_path / 'docs'}")
            await _until(lambda: told(app))
            assert "Cannot open docs: the config is [bold]broken" in told(app)[-1]
            assert "\x1b" not in told(app)[-1]
            assert app.opening is None
            await ask(app, pilot, "what resets the board?", 1)
            app.exit()

        machine.run(act)
        assert machine.places.place == machine.path("app")
        assert "closed" not in machine.trees["app"].done

    def test_a_path_that_is_no_folder_keeps_the_line(self, tmp_path) -> None:
        machine = Machine(tmp_path)

        async def act(app: Any, pilot: Any) -> None:
            typed = f"/tree {tmp_path / 'none'}"
            await line(app, pilot, typed)
            assert told(app) == [f"{tmp_path / 'none'} is no folder."]
            assert field(app).value == typed
            app.exit()

        machine.run(act)

    @pytest.mark.parametrize(
        "typed", ["~no-such-user/x", "/srv/a\0b", "/" + "x" * 5000]
    )
    def test_a_path_that_does_not_resolve_keeps_the_chat(self, tmp_path, typed) -> None:
        """The error of such a path ended the window with a traceback."""
        machine = Machine(tmp_path)

        async def act(app: Any, pilot: Any) -> None:
            assert app.change_place("/tree", typed) is False
            await pilot.pause()
            assert told(app)[-1].startswith("Cannot read ")
            await line(app, pilot, "why")
            await _until(lambda: machine.trees["app"].asked)
            app.exit()

        machine.run(act)
        assert machine.opened == []

    def test_the_last_of_two_choices_wins(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        machine.gate.clear()

        async def first(app: Any, pilot: Any) -> None:
            await line(app, pilot, f"/tree {tmp_path / 'docs'}")
            await _until(lambda: machine.opened == ["docs"])
            await line(app, pilot, f"/tree {tmp_path / 'old'}")
            await _until(lambda: machine.opened == ["docs", "old"])
            machine.gate.set()
            await over(app)

        async def second(app: Any, _pilot: Any) -> None:
            assert "ish chat  old" in status(app)
            await _until(lambda: "closed" in machine.trees["docs"].done)
            app.exit()

        machine.run(first, second)

    def test_an_open_that_fails_late_leaves_the_newer_choice(self, tmp_path) -> None:
        """The person chose another tree, so the first failure says nothing."""
        machine = Machine(tmp_path)
        machine.gates = {"docs": threading.Event(), "old": threading.Event()}
        machine.failures = {"docs": OSError("The disk of docs is gone.")}

        def opening() -> list[threading.Thread]:
            return [t for t in threading.enumerate() if t.name == "ish-open-place"]

        async def first(app: Any, pilot: Any) -> None:
            await line(app, pilot, f"/tree {tmp_path / 'docs'}")
            await _until(lambda: machine.opened == ["docs"])
            await line(app, pilot, f"/tree {tmp_path / 'old'}")
            await _until(lambda: machine.opened == ["docs", "old"])
            machine.gates["docs"].set()
            await _until(lambda: len(opening()) == 1)
            await pilot.pause()
            assert "opening old…" in status(app)
            assert not told(app)
            machine.gates["old"].set()
            await over(app)

        async def second(app: Any, _pilot: Any) -> None:
            assert "ish chat  old" in status(app)
            app.exit()

        machine.run(first, second)

    def test_a_choice_of_the_open_tree_ends_the_wait(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        machine.gate.clear()

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, f"/tree {tmp_path / 'docs'}")
            assert "opening docs…" in status(app)
            await line(app, pilot, f"/tree {tmp_path / 'app'}")
            assert app.opening is None
            machine.gate.set()
            await _until(lambda: "closed" in machine.trees["docs"].done)
            app.exit()

        machine.run(act)

    def test_a_program_that_ends_during_the_wait_closes_the_tree(
        self, tmp_path
    ) -> None:
        machine = Machine(tmp_path)
        machine.gate.clear()

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, f"/tree {tmp_path / 'docs'}")
            await _until(lambda: machine.opened)
            app.exit()

        assert machine.run(act) is None
        machine.gate.set()
        opener = [t for t in threading.enumerate() if t.name == "ish-open-place"]
        for thread in opener:
            thread.join(10)
        assert machine.trees["docs"].done == ["closed"]


class TestNoServer:
    """Case 3: with no server set, a request for it says so and asks nothing."""

    def test_it_says_where_to_set_one(self, tmp_path) -> None:
        machine = Machine(tmp_path, remote="")

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, "/server")
            assert told(app) == [NO_SERVER]
            await pilot.press("ctrl+r")
            await pilot.pause()
            last = app.screen.query_one("#no-server", Static)
            assert str(last.content) == NO_SERVER
            assert len(rows(app)) == 1
            await pilot.press("ctrl+r")
            assert told(app) == [NO_SERVER, NO_SERVER]
            assert isinstance(app.screen, PlacesScreen)
            app.exit()

        machine.run(act)
        assert machine.server.requests == []

    def test_a_server_with_no_tree_beside_it_says_how_to_open_one(
        self, tmp_path
    ) -> None:
        machine = Machine(tmp_path, side="")

        async def act(app: Any, pilot: Any) -> None:
            await pilot.press("ctrl+r")
            await pilot.pause()
            await pilot.press("ctrl+r")
            assert told(app) == [NO_TREE]
            app.exit()

        machine.run(act)


class TestNotSignedIn:
    """Case 4: the text of the client names the command, and a retry works."""

    def test_a_retry_works_with_no_restart(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        text = f"{HOST} refused your login. Run: ish remote login"
        machine.server.refusal = ChunkSourceError(text)

        async def first(app: Any, pilot: Any) -> None:
            await line(app, pilot, "/server")
            await _until(lambda: told(app))
            assert "ish remote login" in told(app)[-1]
            assert app._notifications and app.opening is None
            machine.server.refusal = None
            await line(app, pilot, "/server")
            await over(app)

        machine.run(first, leave)


class TestAServerThatNeverAnswers:
    """Case 5: the window stays in use during the wait, and Esc ends it."""

    def test_esc_stops_the_wait(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        machine.server.answer.clear()

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, "/server")
            assert f"connecting to {HOST}… · esc stops" in status(app)
            await pilot.press("escape")
            assert "connecting" not in status(app)
            machine.server.answer.set()
            await app.workers.wait_for_complete()
            assert not app._exit
            app.exit()

        machine.run(act)
        assert machine.places.place == machine.path("app")

    def test_a_question_stops_the_wait(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        machine.server.answer.clear()

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, "/server")
            await ask(app, pilot, "what resets the board?", 1)
            assert told(app) == ["The chat stays on app."]
            machine.server.answer.set()
            await app.workers.wait_for_complete()
            assert not app._exit
            app.exit()

        machine.run(act)

    def test_a_timeout_says_that_the_server_did_not_answer(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        failure = ChunkSourceError(f"Cannot reach {HOST}: timed out")
        failure.__cause__ = TimeoutError("timed out")
        machine.server.refusal = failure

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, "/server")
            await _until(lambda: told(app))
            assert told(app)[-1].startswith(f"{HOST} did not answer")
            app.exit()

        machine.run(act)


class TestDuringAReply:
    """Case 6: a reply keeps the place, and a chat that is not kept asks first."""

    def test_a_switch_waits_for_the_reply(self, tmp_path) -> None:
        machine = Machine(tmp_path)
        machine.trees["app"].answer.clear()

        async def act(app: Any, pilot: Any) -> None:
            await line(app, pilot, "what resets the board?")
            await _until(lambda: app.answering)
            await line(app, pilot, "/server")
            assert told(app) == [WAIT]
            assert field(app).value == "/server"
            await pilot.press("ctrl+r")
            await pilot.pause()
            await pilot.press("down", "enter")
            assert told(app) == [WAIT, WAIT]
            assert isinstance(app.screen, PlacesScreen)
            machine.trees["app"].answer.set()
            await _until(lambda: not app.answering)
            app.exit()

        machine.run(act)
        assert machine.server.requests == []

    @pytest.mark.parametrize("key", ["n", "escape"])
    def test_a_chat_that_is_not_kept_stays_on_any_other_key(
        self, tmp_path, key
    ) -> None:
        machine = Machine(tmp_path, keep=False)

        async def act(app: Any, pilot: Any) -> None:
            await ask(app, pilot, "what resets the board?", 1)
            await pilot.press("ctrl+r")
            await pilot.pause()
            await pilot.press("ctrl+r")
            await _until(lambda: isinstance(app.screen, ConfirmScreen))
            await pilot.press(key)
            await pilot.pause()
            assert not isinstance(app.screen, ConfirmScreen | PlacesScreen)
            assert app.opening is None
            app.exit()

        machine.run(act)
        assert machine.server.requests == []

    def test_a_chat_whose_save_failed_asks_and_is_not_called_kept(
        self, tmp_path
    ) -> None:
        """The next window said that such a chat is kept."""
        machine = Machine(tmp_path)

        def full(_chat: StoredChat) -> None:
            raise OSError("Read-only file system")

        machine.trees["app"].store.save = full

        async def first(app: Any, pilot: Any) -> None:
            await ask(app, pilot, "what resets the board?", 1)
            await line(app, pilot, "/server")
            await _until(lambda: isinstance(app.screen, ConfirmScreen))
            await pilot.press("y")
            await over(app)

        async def second(app: Any, _pilot: Any) -> None:
            assert told(app) == [f"Reading {HOST}."]
            app.exit()

        machine.run(first, second)

    def test_only_y_leaves_a_chat_that_is_not_kept(self, tmp_path) -> None:
        machine = Machine(tmp_path, keep=False)

        async def first(app: Any, pilot: Any) -> None:
            await ask(app, pilot, "what resets the board?", 1)
            await line(app, pilot, "/server")
            await _until(lambda: isinstance(app.screen, ConfirmScreen))
            await pilot.press("y")
            await over(app)

        async def second(app: Any, _pilot: Any) -> None:
            assert told(app) == [f"Reading {HOST}."]
            app.exit()

        machine.run(first, second)


class TestTheKeyBarFits:
    """The key of the list shows in the bar, which fits 80 columns."""

    @pytest.mark.parametrize("keymap", ["standard", "vim"])
    def test_at_80_columns(self, tmp_path, keymap) -> None:
        machine = Machine(tmp_path)
        session = machine.trees["app"]
        session.settings = replace(session.settings, tui_keymap=keymap)

        async def act(app: Any, pilot: Any) -> None:
            for mode in ("insert", "normal"):
                bar = app.query_one("#keys", Static)
                assert "^r tree" in str(bar.content), mode
                assert len(str(bar.content)) <= bar.size.width, mode
                if keymap == "vim":
                    await pilot.press("escape")
                    await pilot.pause()
            app.exit()

        machine.run(act, size=(80, 24))


class TestSeveralServers:
    """With several servers set, the person names the one to read."""

    def machine(self, tmp_path) -> Machine:
        machine = Machine(tmp_path, remote="")
        machine.places.servers = [
            Place(machine.server.place, "docs"),
            Place("https://lab.example.invalid/mcp", "lab"),
        ]
        return machine

    def test_no_name_asks_for_one_and_a_name_opens_it(self, tmp_path) -> None:
        machine = self.machine(tmp_path)
        several = "Several servers are set. Name one: docs, lab."

        async def ask_for(app: Any, pilot: Any) -> None:
            await line(app, pilot, "/server")
            assert told(app) == [several]
            assert field(app).value == "/server"
            await pilot.press("ctrl+r")
            await pilot.pause()
            assert [row.split()[0] for row in rows(app)[-2:]] == ["docs", "lab"]
            await pilot.press("ctrl+r")
            assert told(app) == [several, several]
            await pilot.press("escape")
            await pilot.pause()
            # The list of the commands closes as the name follows the command.
            field(app).value = "/server docs"
            await pilot.pause()
            await pilot.press("enter")
            await over(app)

        machine.run(ask_for, leave)
        assert machine.server.requests == ["index_status"]
        assert machine.places.place == Place(machine.server.place)

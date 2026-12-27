"""Test the places a front end reads, and the way from one to the next."""

import gc
import json
import threading
import weakref
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ish.application.progress import EMBED, Progress
from ish.domain.chunk import Chunk
from ish.domain.match import Match
from ish.interfaces import places, refresher, service
from ish.interfaces.places import (
    Carried,
    Kept,
    Known,
    NoFolder,
    Opened,
    Place,
    Places,
    Refresh,
    Switch,
)
from ish.interfaces.python.session import Reach
from ish.settings import ConfigError, Settings

URL = "https://me:secret@ish.example.com:8443/mcp?token=abc"
SERVER = "https://ish.example.com/mcp"
CHUNK = Chunk(Path("a.py"), "def f(): ...", "function", "python", "f", 1, 1)


@pytest.fixture(autouse=True)
def uncapped(monkeypatch) -> None:
    """Load no numpy for a refresh."""
    monkeypatch.setattr(refresher, "cap_blas_threads", lambda: None)


def _until(event: threading.Event) -> None:
    """Wait for *event*, and fail when it never comes."""
    assert event.wait(10), "the event never came"


class Tree:
    """Stand in for the session of a tree, and record what uses it in order."""

    passed_by = False

    def __init__(self, path: str | Path = "/src/app") -> None:
        self.place = str(path)
        self.done: list[str] = []
        self.failure: Exception | None = None
        self.model_failure: Exception | None = None
        self.reached = Reach()
        # Set when the refresh may end.
        self.release = threading.Event()
        self.release.set()
        self.refreshing = threading.Event()

    def refresh_pending(self) -> ExitStack:
        return ExitStack()

    def refresh(self, on_progress: Callable[[Progress], None]) -> int:
        self.done.append("refresh")
        on_progress(Progress(EMBED, done=1, total=2))
        self.refreshing.set()
        self.release.wait()
        if self.failure is not None:
            raise self.failure
        self.done.append("refreshed")
        return 2

    def reach(self) -> Reach:
        return self.reached

    def held(self) -> int:
        if self.failure is not None:
            raise self.failure
        return 1

    def warm(self) -> None:
        if self.model_failure is not None:
            raise self.model_failure

    def close(self) -> None:
        self.done.append("close")

    def search(self, query: str, limit: int, *, stored: bool) -> list[Match]:
        self.done.append(f"search {query} {limit} {stored}")
        return [Match(CHUNK, 0.9)]

    def chunks(self, query: str, *, stored: bool) -> list[Chunk]:
        self.done.append(f"chunks {query} {stored}")
        return [CHUNK, CHUNK, CHUNK]


class Client:
    """Stand in for the client of a server."""

    def __init__(self, place: str = SERVER) -> None:
        self.place = place
        self.asked: list[str] = []
        self.failure: Exception | None = None

    def read(self, tool: str, _arguments: dict) -> str:
        self.asked.append(tool)
        if self.failure is not None:
            raise self.failure
        return "{}"

    def find(self, query: str, limit: int) -> list[Match]:
        self.asked.append(f"find {query} {limit}")
        return [Match(CHUNK, 0.8)]


def refused(*_arguments: object) -> Any:
    raise AssertionError("nothing may open here")


def held(shown: Any, refresh: Refresh | None = None, **given: Any) -> Places:
    """Return the holder of *shown*, which opens nothing unless *given* says how."""
    ways: dict[str, Any] = {
        "open_tree": refused,
        "open_server": refused,
        "known": Known,
    }
    return Places(Opened(shown, refresh=refresh), **(ways | given))


class TestTheWords:
    def test_a_server_has_one_name_with_its_port_and_no_user_part(self) -> None:
        place = Place(URL)
        assert place.name == place.host == "ish.example.com:8443"
        assert place.opening == "connecting to ish.example.com:8443…"

    def test_a_tree_is_named_by_its_folder(self) -> None:
        place = Place("/src/app")
        assert (place.host, place.name, place.path) == (None, "app", Path("/src/app"))
        assert place.opening == "opening app…"
        assert Place("/").name == "/"

    def test_a_folder_name_writes_no_control_character(self) -> None:
        assert "\x1b" not in Place("/src/\x1b[31mred").name
        row = places.Row(Place("/s\x1b[31m/red"))
        assert "\x1b" not in row.detail("a\x1b[31m note")

    def test_a_missing_login_names_the_command(self) -> None:
        assert places.needs_login(OSError("Run: ish remote login"))
        assert not places.needs_login("Cannot reach the server")

    def test_a_typed_path_is_made_whole(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        for name in ("app", "lib"):
            (tmp_path / name).mkdir()
        assert places.tree_at("~/app/../lib").path == (tmp_path / "lib").resolve()

    def test_the_home_directory_is_written_short(self, monkeypatch) -> None:
        monkeypatch.setattr(Path, "home", lambda: Path("/home/me"))
        assert places.short_path(Path("/home/me")) == "~"
        assert places.short_path(Path("/home/me/src")) == "~/src"
        assert places.short_path(Path("/srv")) == "/srv"

    def test_a_user_with_no_home_sees_the_whole_path(self, monkeypatch) -> None:
        def none() -> Path:
            raise RuntimeError("Could not determine home directory.")

        monkeypatch.setattr(Path, "home", none)
        assert places.short_path(Path("/srv/app")) == "/srv/app"


class TestAPathThatNamesNoFolder:
    """Each typed path ends in one line, and never in an error of Python."""

    @pytest.mark.parametrize(
        ("typed", "told"),
        [
            ("~no-such-user/x", "Cannot read ~no-such-user/x: "),
            ("/srv/a\0b", "Cannot read /srv/ab: "),
            ("/srv/no-such-folder", "/srv/no-such-folder is no folder."),
            (__file__, "test_places.py is no folder."),
            (f"{__file__}/x", "test_places.py/x is no folder."),
        ],
    )
    def test_it_says_so_in_one_line(self, typed: str, told: str) -> None:
        with pytest.raises(NoFolder) as refused:
            places.tree_at(typed)
        assert told in str(refused.value)
        assert str(refused.value).endswith(".")
        assert not str(refused.value).endswith("..")

    def test_a_long_paste_is_cut(self) -> None:
        with pytest.raises(NoFolder) as refused:
            places.tree_at("/" + "x" * 9000)
        assert "File name too long" in str(refused.value)
        assert len(str(refused.value)) < 300

    def test_a_link_that_leads_to_itself(self, tmp_path: Path) -> None:
        loop = tmp_path / "loop"
        loop.symlink_to(loop)
        with pytest.raises(NoFolder, match=r"^Cannot read .*loop: "):
            places.tree_at(str(loop))

    def test_a_folder_with_no_permission(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setattr(places.os, "access", lambda _path, _mode: False)
        with pytest.raises(NoFolder, match=r"^Cannot read .*: Permission denied\.$"):
            places.tree_at(str(tmp_path))

    def test_no_character_of_the_path_reaches_the_terminal(self) -> None:
        with pytest.raises(NoFolder) as refused:
            places.tree_at("/srv/go\x1b[31mne\nx")
        assert "\x1b" not in str(refused.value)
        assert "\n" not in str(refused.value)


class TestWhyNot:
    def test_a_missing_login_shows_the_text_of_the_client(self) -> None:
        said = places.why_not(Place(URL), OSError(f"{URL} refused: ish remote login"))
        assert said == "https://ish.example.com:8443/mcp refused: ish remote login"

    def test_a_silent_server_has_a_line_of_its_own(self) -> None:
        exc = ValueError("Cannot reach it")
        exc.__cause__ = OSError("wrapped")
        exc.__cause__.__cause__ = TimeoutError("timed out")
        said = places.why_not(Place(SERVER), exc)
        assert said == "ish.example.com did not answer: timed out"

    def test_a_timeout_that_an_error_gives_as_its_reason_counts(self) -> None:
        exc = OSError("no")
        exc.reason = TimeoutError()  # type: ignore[attr-defined]
        said = places.why_not(Place(SERVER), exc)
        assert said == "ish.example.com did not answer: timed out"

    def test_another_failure_names_the_place_and_no_secret(self) -> None:
        said = places.why_not(Place(URL), OSError(f"Cannot reach {URL}:\nrefused"))
        assert said.startswith("Cannot open ish.example.com:8443: Cannot reach https:")
        assert "secret" not in said and "abc" not in said and "\n" not in said
        assert places.why_not(Place("/a/b"), OSError("bad")) == "Cannot open b: bad"


class TestTheList:
    def test_each_tree_shows_once_the_recent_ones_first(self) -> None:
        found = places.listed(["/a", "/b"], [Path("/b"), Path("/c")], [Path("/a")])
        assert found == [Path("/a"), Path("/b"), Path("/c")]

    def test_the_server_comes_last_and_only_when_it_is_set(self) -> None:
        shown = Place("/b")
        found = places.rows([Path("/a"), Path("/b")], [Place(SERVER)], shown)
        assert [row.place.key for row in found] == ["/a", "/b", SERVER]
        assert [row.open for row in found] == [False, True, False]
        assert len(places.rows([Path("/a")], [], shown)) == 1

    def test_a_row_says_the_side_the_folder_and_the_state(self) -> None:
        tree = places.Row(Place("/src/app"), open=True)
        assert tree.detail() == "This machine · /src · open"
        assert places.Row(Place("/s/a")).detail(places.GONE).endswith("Folder is gone")
        assert places.Row(Place(SERVER)).detail("x") == "Team server · x"

    @pytest.mark.parametrize(
        ("cells", "folder"),
        [(60, "/deep/in/a/long/path"), (46, "…/a/long/path"), (30, "")],
    )
    def test_a_narrow_row_cuts_the_folder_and_never_the_state(
        self, cells, folder
    ) -> None:
        row = places.Row(Place("/deep/in/a/long/path/app"))
        said = row.detail(places.GONE, cells)
        parts = ["This machine", folder, "Folder is gone"]
        assert said == " · ".join(part for part in parts if part)


class TestTheTreesOpenedLast:
    def test_a_tree_that_opens_comes_first_and_once(self) -> None:
        assert places.recent() == []
        places.remember("/a")
        places.remember("/b")
        assert places.remember("/a") == ["/a", "/b"] == places.recent()
        assert places.forget("/a") == ["/b"] == places.recent()

    def test_the_file_keeps_eight(self) -> None:
        for number in range(10):
            places.remember(f"/t{number}")
        assert len(places.recent()) == places.RECENT_TREES
        assert places.recent()[0] == "/t9"

    @pytest.mark.parametrize("text", ["{", '{"a": 1}', "[1]"])
    def test_a_damaged_file_gives_none(self, text: str, tmp_path: Path) -> None:
        file = tmp_path / "trees.json"
        file.write_text(text)
        assert places.recent(file) == []

    def test_a_given_list_starts_an_absent_file_only(self, tmp_path: Path) -> None:
        file = tmp_path / "state" / "trees.json"
        assert places.adopt([], file) == []
        assert not file.exists()
        assert places.adopt(["/a"], file) == ["/a"]
        assert places.adopt(["/b"], file) == ["/a"]
        assert json.loads(file.read_text()) == ["/a"]
        assert [p.name for p in file.parent.iterdir()] == ["trees.json"]


class TestASearchOfEitherSide:
    def test_a_server_searches_words_and_lists_nothing(self) -> None:
        client = Client()
        found = places.find(client, "dog", 5, server=True, ranked=True)
        assert found == ([Match(CHUNK, 0.8)], 1)
        assert places.find(client, "", 5, server=True, ranked=False) == ([], 0)
        assert client.asked == ["find dog 5"]

    def test_a_tree_searches_words_and_lists_for_filters_alone(self) -> None:
        tree = Tree()
        found = places.find(tree, "dog", 5, server=False, ranked=True, stored=False)
        assert found == ([Match(CHUNK, 0.9)], 1)
        found = places.find(tree, "lang:py", 2, server=False, ranked=False)
        assert found == ([Match(CHUNK, 0.0)] * 2, 3)
        assert tree.done == ["search dog 5 False", "chunks lang:py True"]


class App:
    """The callbacks of one app, which record what the refresh gives."""

    def __init__(self) -> None:
        self.got: list[tuple[str, Any]] = []
        self.ended = threading.Event()
        self.model = threading.Event()
        self.stepped = threading.Event()

    def listen(self, refresh: Refresh) -> None:
        refresh.start(
            on_step=self.step,
            on_ready=self.ready,
            on_error=self.error,
            on_model_error=self.model_error,
            before=lambda: self.got.append(("before", None)),
        )

    def step(self, step: Progress) -> None:
        self.got.append(("step", step.done))
        self.stepped.set()

    def ready(self, reach: Reach) -> None:
        self.got.append(("ready", reach))
        self.ended.set()

    def error(self, exc: Exception) -> None:
        self.got.append(("error", str(exc)))
        self.ended.set()

    def model_error(self, exc: Exception) -> None:
        self.got.append(("model", str(exc)))
        self.model.set()

    @property
    def names(self) -> list[str]:
        return [name for name, _value in self.got]


class TestTheRefreshOfAnOpenTree:
    def test_what_is_stored_shows_before_a_step_and_the_end_comes_last(self) -> None:
        tree, app = Tree(), App()
        tree.release.clear()
        refresh = Refresh(tree)
        app.listen(refresh)
        _until(app.stepped)
        tree.release.set()
        _until(app.ended)
        assert app.names == ["before", "step", "ready"]
        refresh.end()

    def test_an_app_that_ended_gets_nothing_and_the_next_gets_the_rest(self) -> None:
        tree, old, new = Tree(), App(), App()
        tree.release.clear()
        tree.model_failure = RuntimeError("no model")
        refresh = Refresh(tree)
        old.listen(refresh)
        _until(old.stepped)
        refresh.stop()
        tree.release.set()
        new.listen(refresh)
        _until(new.ended)
        _until(new.model)
        assert old.names == ["before", "step"]
        assert new.names[0] == "before"
        assert new.names[-2:] == ["ready", "model"]
        # One refresh served both.
        assert tree.done.count("refresh") == 1
        refresh.end()

    def test_an_app_that_ended_is_let_go_while_the_refresh_runs(self) -> None:
        """A listener that stays keeps its whole window, about 1 MiB a switch."""
        tree = Tree()
        tree.release.clear()
        refresh = Refresh(tree)
        gone = []
        for _ in range(3):
            app = App()
            app.listen(refresh)
            _until(app.stepped)
            gone.append(weakref.ref(app))
            threads = [one for one in threading.enumerate() if "-events" in one.name]
            refresh.stop()
            for thread in threads:
                thread.join(10)
            del app, thread, threads
        gc.collect()
        assert [one() for one in gone] == [None, None, None]
        tree.release.set()
        refresh.end()

    def test_a_late_app_gets_the_end_and_no_old_step(self) -> None:
        tree, first, late = Tree(), App(), App()
        refresh = Refresh(tree)
        first.listen(refresh)
        _until(first.ended)
        late.listen(refresh)
        _until(late.ended)
        assert late.names == ["before", "ready"]
        refresh.end()

    def test_a_refresh_that_fails_says_so(self) -> None:
        tree, app = Tree(), App()
        tree.failure = RuntimeError("no embedder")
        refresh = Refresh(tree)
        app.listen(refresh)
        _until(app.ended)
        assert app.got[-1] == ("error", "no embedder")
        refresh.end()

    def test_the_end_waits_for_the_refresh_that_runs(self) -> None:
        tree, app = Tree(), App()
        tree.release.clear()
        refresh = Refresh(tree)
        app.listen(refresh)
        _until(tree.refreshing)
        ending = threading.Thread(target=refresh.end)
        ending.start()
        assert ending.is_alive()
        tree.release.set()
        ending.join(10)
        assert not ending.is_alive()
        assert tree.done[-1] == "refreshed"
        # The app that ended draws nothing more.
        assert "ready" not in app.names

    def test_a_callback_that_fails_is_an_error_of_the_app(self) -> None:
        tree, app = Tree(), App()

        def broken(_reach: Reach) -> None:
            raise RuntimeError("cannot draw")

        refresh = Refresh(tree)
        refresh.start(on_step=app.step, on_ready=broken, on_error=app.error)
        _until(app.ended)
        assert app.got[-1] == ("error", "cannot draw")
        refresh.end()

    def test_an_app_that_refuses_the_error_too_harms_nothing(self) -> None:
        tree, late, told = Tree(), App(), threading.Event()

        def broken(value: object) -> None:
            if isinstance(value, Exception):
                told.set()
            raise RuntimeError("cannot draw")

        refresh = Refresh(tree)
        refresh.start(on_step=broken, on_ready=broken, on_error=broken)
        _until(told)
        late.listen(refresh)
        _until(late.ended)
        refresh.end()

    def test_an_app_that_ends_during_a_call_reports_no_error(self) -> None:
        tree, app = Tree(), App()
        inside, go_on = threading.Event(), threading.Event()

        def ended(_reach: Reach) -> None:
            inside.set()
            go_on.wait()
            raise RuntimeError("App is not running")

        refresh = Refresh(tree)
        refresh.start(on_step=app.step, on_ready=ended, on_error=app.error)
        _until(inside)
        refresh.stop()
        go_on.set()
        refresh.end()
        assert "error" not in app.names


class TestWhereThePersonCanGo:
    def test_the_other_side_of_a_tree_is_the_server_that_is_set(self) -> None:
        assert held(Tree(), remote=SERVER).other == Place(SERVER)
        here = held(Tree())
        assert here.other is None
        assert here.no_other == places.NO_SERVER

    def test_the_other_side_of_the_server_is_the_tree(self) -> None:
        there = held(Client(), remote=SERVER)
        assert there.other is None
        assert there.no_other == places.NO_TREE
        places.remember("/src/lib")
        assert there.other == Place("/src/lib")
        there.arrive(Switch(Opened(Tree("/src/app"))))
        there.arrive(Switch(Opened(Client())))
        assert there.other == Place("/src/app")

    def test_the_rows_start_with_the_open_tree(self) -> None:
        places.remember("/src/lib")
        known = Known([Path("/srv/kept")], [Path("/srv/live")])
        here = held(Tree(), remote=SERVER, known=lambda: known)
        keys = [row.place.key for row in here.rows()]
        assert keys == ["/src/app", "/src/lib", "/srv/kept", "/srv/live", SERVER]
        assert here.rows()[0].open
        there = held(Client(), remote=SERVER)
        assert [row.place.key for row in there.rows()] == ["/src/lib", SERVER]

    @pytest.mark.parametrize(
        "failure",
        [
            ConfigError("ish.toml is no TOML."),
            RuntimeError("Could not determine home directory."),
            OSError("Permission denied"),
            ValueError("embedded null byte"),
        ],
    )
    def test_a_setting_that_does_not_read_leaves_the_rest(
        self, monkeypatch, failure
    ) -> None:
        """A ConfigError is no ValueError, and it ended the chat."""

        def broken() -> list[Path]:
            raise failure

        alive = SimpleNamespace(tree=Path("/live"), status=object())
        monkeypatch.setattr(service, "watched", broken)
        monkeypatch.setattr(service, "kept", lambda _trees: [alive])
        here = held(Tree(), known=places._known_trees)
        assert [row.place.name for row in here.rows()] == ["app", "live"]
        assert here.unread == f"The list has no tree of watch_trees: {failure}"

    def test_a_status_that_does_not_read_leaves_the_rest(self, monkeypatch) -> None:
        def broken(_trees: object) -> Any:
            raise PermissionError("Permission denied")

        monkeypatch.setattr(service, "watched", lambda: [Path("/kept")])
        monkeypatch.setattr(service, "kept", broken)
        here = held(Tree(), known=places._known_trees)
        assert [row.place.name for row in here.rows()] == ["app", "kept"]
        assert here.unread == "The list has no tree of ish-daemon: Permission denied"

    def test_the_trees_of_the_service_are_read_from_it(self, monkeypatch) -> None:
        alive = SimpleNamespace(tree=Path("/live"), status=object())
        quiet = SimpleNamespace(tree=Path("/quiet"), status=None)
        monkeypatch.setattr(service, "watched", lambda: [Path("/kept")])
        monkeypatch.setattr(service, "kept", lambda _trees: [alive, quiet])
        assert places._known_trees() == Known([Path("/kept")], [Path("/live")])


class TestTheNotes:
    def _note(self, signed_in: Callable[[], Any]) -> str:
        there = held(Client(), remote=SERVER, signed_in=lambda _url: signed_in())
        return there.notes(there.rows())[SERVER]

    def test_a_folder_that_is_gone_says_so(self, tmp_path: Path) -> None:
        places.remember(tmp_path / "old")
        here = held(Tree(tmp_path))
        assert here.notes(here.rows()) == {str(tmp_path / "old"): "Folder is gone"}

    def test_the_server_says_who_is_signed_in(self) -> None:
        signed = SimpleNamespace(user="sam", expires=1_800_000_000.0)
        assert self._note(lambda: signed).startswith("signed in as sam until 2027-01-")
        assert self._note(lambda: None) == "not signed in"

    def test_a_token_of_the_environment_signs_in_too(self, monkeypatch) -> None:
        monkeypatch.setenv("ISH_MCP_TOKEN", "example")
        assert self._note(lambda: None) == ""

    def test_a_login_that_cannot_be_read_says_why(self) -> None:
        def broken() -> Any:
            raise OSError("denied")

        assert self._note(broken) == "cannot read the login: denied"


class TestAPlaceOpens:
    def test_a_tree_opens_and_nothing_changes_yet(self) -> None:
        old, new = Tree("/old"), Tree("/new")
        here = held(old, open_tree=lambda _path: Opened(new))
        opened = here.open(Place("/new"))
        assert opened.session is new
        assert here.place == Place("/old")
        assert here.tree is not opened
        assert old.done == new.done == []

    def test_the_open_tree_needs_no_work(self) -> None:
        here = held(Tree("/old"))
        assert here.open(Place("/old")) is here.tree

    def test_a_tree_whose_index_fails_is_closed_again(self) -> None:
        new = Tree("/new")
        new.failure = OSError("locked")
        here = held(Tree("/old"), open_tree=lambda _path: Opened(new))
        with pytest.raises(OSError, match="locked"):
            here.open(Place("/new"))
        assert new.done == ["close"]

    def test_the_client_is_built_once_and_asked_each_time(self) -> None:
        client = Client()
        built: list[int] = []

        def build(_url: str) -> Opened:
            built.append(1)
            return Opened(client)

        here = held(Tree(), remote=SERVER, open_server=build)
        here.arrive(Switch(here.open(Place(SERVER))))
        here.open(Place(SERVER))
        assert (built, client.asked) == ([1], ["index_status"] * 2)

    def test_a_new_login_needs_no_restart(self) -> None:
        old, new = Client(), Client()
        there = held(old, remote=SERVER, open_server=lambda _url: Opened(new))
        old.failure = OSError("refused your login. Run: ish remote login")
        assert there.open(Place(SERVER)).session is new
        old.failure = OSError("HTTP 500")
        with pytest.raises(OSError, match="500"):
            there.open(Place(SERVER))

    def test_the_refusal_of_a_first_login_goes_to_the_caller(self) -> None:
        def build(_url: str) -> Opened:
            raise OSError("Set ISH_MCP_TOKEN, or run: ish remote login")

        here = held(Tree(), remote=SERVER, open_server=build)
        with pytest.raises(OSError, match="ish remote login"):
            here.open(Place(SERVER))
        assert here.place == Place("/src/app")

    def test_a_tree_that_nobody_wants_is_closed(self) -> None:
        here, late = held(Tree("/old")), Tree("/late")
        here.drop(Opened(late))
        assert late.done == ["close"]
        assert here.tree is not None
        here.drop(here.tree)
        here.drop(Opened(Client()))
        assert here.tree.session.done == []


class TestAPlaceShows:
    def test_a_side_switch_leaves_no_tree(self) -> None:
        here = held(Tree(), remote=SERVER)
        tree = here.tree
        assert here.arrive(Switch(Opened(Client()))) is None
        assert here.place == Place(SERVER)
        assert tree is not None and here.tree is tree
        assert here.arrive(Switch(tree)) is None
        assert here.place == Place("/src/app")

    def test_a_tree_switch_gives_the_old_tree_to_close(self) -> None:
        here = held(Tree("/old"))
        old, new = here.tree, Opened(Tree("/new"))
        assert here.arrive(Switch(new)) is old
        assert here.shown is here.tree is new
        assert places.recent() == ["/new", "/old"]

    def test_a_file_that_a_program_started_on_is_no_tree_to_open(
        self, tmp_path
    ) -> None:
        one = tmp_path / "one.py"
        one.write_text("x = 1\n")
        here = held(Tree(str(one)))
        here.arrive(Switch(Opened(Tree("/new"))))
        assert places.recent() == ["/new"]

    def test_a_list_that_cannot_be_written_stops_no_switch(self, monkeypatch) -> None:
        def broken(_tree: str) -> Any:
            raise OSError("read-only")

        monkeypatch.setattr(places, "remember", broken)
        here = held(Tree("/old"))
        here.arrive(Switch(Opened(Tree("/new"))))
        assert here.place == Place("/new")
        held(Client()).remember_tree()

    def test_each_place_keeps_its_own_chat(self) -> None:
        here = held(Tree())
        tree = here.tree
        here.keep(Kept(model="haiku"))
        here.arrive(Switch(Opened(Client())))
        assert here.kept == Kept()
        assert tree is not None
        here.arrive(Switch(tree))
        assert here.kept.model == "haiku"


class TestTheOldTreeCloses:
    def test_the_refresh_ends_then_the_workers_then_the_session(self) -> None:
        tree, app = Tree("/old"), App()
        tree.release.clear()
        refresh = Refresh(tree)
        here = held(tree, refresh)
        app.listen(refresh)
        _until(tree.refreshing)

        class Worker:
            def join(self) -> None:
                tree.done.append("worker")

        left = here.arrive(Switch(Opened(Tree("/new")), workers=(Worker(),)))
        assert left is not None
        leaving = threading.Thread(target=left.leave)
        leaving.start()
        assert tree.done == ["refresh"]
        tree.release.set()
        leaving.join(10)
        assert tree.done == ["refresh", "refreshed", "worker", "close"]

    def test_a_program_that_ends_waits_for_no_refresh(self) -> None:
        tree, app = Tree(), App()
        tree.release.clear()
        refresh = Refresh(tree)
        here = held(tree, refresh)
        app.listen(refresh)
        _until(tree.refreshing)
        here.close()
        assert tree.done == ["refresh", "close"]
        tree.release.set()
        refresh.end()

    def test_a_program_that_never_refreshed_closes_too(self) -> None:
        bare = held(Tree())
        bare.close()
        assert bare.shown.session.done == ["close"]
        held(Client()).close()


class TestOneAppAfterAnother:
    def test_the_loop_ends_with_the_first_value_that_is_no_switch(self) -> None:
        old, new = Tree("/old"), Tree("/new")
        closed = threading.Event()
        old.close = closed.set  # type: ignore[method-assign]
        here = held(old)
        shown: list[tuple[str, str]] = []

        def run(carried: Carried) -> Any:
            shown.append((here.place.name, carried.text))
            if len(shown) == 1:
                return Switch(Opened(new), Carried(text="why"))
            return 0

        assert places.in_turn(here, run) == 0
        assert shown == [("old", ""), ("new", "why")]
        _until(closed)

    def test_a_value_that_is_a_tuple_ends_after_one_app(self) -> None:
        assert places.in_turn(held(Tree()), lambda _c: (CHUNK, 0.5)) == (CHUNK, 0.5)


LAB = Place("https://lab.example.invalid/mcp", "lab")
DOCS = Place("https://docs.example.invalid/mcp", "docs")


class TestSeveralServers:
    """One server needs no name. With several, the person names one."""

    def test_the_settings_give_each_server_with_its_name(self) -> None:
        settings = Settings(
            remote=SERVER, remotes=(f"lab={LAB.key}", f"docs={DOCS.key}")
        )
        found = places.servers_of(settings)
        assert found == [LAB, DOCS, Place(SERVER)]
        assert [place.name for place in found[:2]] == ["lab", "docs"]

    def test_a_name_chooses_and_no_name_asks_for_one(self) -> None:
        both = [LAB, DOCS]
        assert places.server_among(both, "", "docs") is DOCS
        assert places.server_among(both, LAB.key) is LAB
        assert places.server_among([LAB], "") is LAB
        with pytest.raises(places.NoServer, match="Name one: lab, docs."):
            places.server_among(both, "")
        with pytest.raises(places.NoServer, match="No server has the name 'x'"):
            places.server_among(both, LAB.key, "x")
        with pytest.raises(places.NoServer, match="No server is set"):
            places.server_among([], "")

    def test_each_server_has_a_client_of_its_own(self) -> None:
        built: list[str] = []

        def build(url: str) -> Opened:
            built.append(url)
            return Opened(Client(url))

        here = held(Tree(), servers=[LAB, DOCS], open_server=build)
        assert here.other is None
        assert here.no_other == "Several servers are set. Name one: lab, docs."
        assert [row.place.name for row in here.rows()][-2:] == ["lab", "docs"]
        for place in (LAB, DOCS, LAB):
            here.arrive(Switch(here.open(place)))
            assert here.place == place
        assert built == [LAB.key, DOCS.key]

    def test_the_way_back_goes_to_the_server_that_showed_last(self) -> None:
        tree = Tree()
        here = held(
            tree, servers=[LAB, DOCS], open_server=lambda url: Opened(Client(url))
        )
        here.arrive(Switch(here.open(DOCS)))
        assert here.other == Place(tree.place)
        assert here.no_other == places.NO_TREE
        assert here.tree is not None
        here.arrive(Switch(here.tree))
        assert here.other == DOCS

    def test_one_server_has_nothing_to_say(self) -> None:
        assert held(Tree(), remote=SERVER).no_other == ""

    def test_the_token_of_one_server_signs_in_to_no_other(self, monkeypatch) -> None:
        monkeypatch.setenv("ISH_MCP_TOKEN", "example")
        monkeypatch.setenv("ISH_MCP_TOKEN_LAB", "example")
        here = held(Tree(), servers=[LAB, DOCS])
        notes = here.notes(here.rows())
        assert (notes[LAB.key], notes[DOCS.key]) == ("", "not signed in")

    @pytest.mark.parametrize(
        ("text", "command"),
        [
            ("Run: ish remote login --url lab", "ish remote login --url lab"),
            ("Run: ish remote login --url lab.", "ish remote login --url lab"),
            ("Run: ish remote login", "ish remote login"),
            ("timeout", "ish remote login"),
        ],
    )
    def test_the_command_to_sign_in_names_the_server(self, text, command) -> None:
        assert places.login_command(text) == command

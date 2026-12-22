"""Test the bound of the sessions that a server keeps open.

Each directory that a client names gets a session: four open files for
each index it reads, and a thread that watches its tree. A server that
kept each of them for good ran out of descriptors.
"""

import json
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces.mcp import server as server_module
from ish.interfaces.mcp.server import IshTools
from ish.settings import Settings
from tests.unit.interfaces.mcp import test_mcp_server as server_tests
from tests.unit.interfaces.mcp.test_mcp_idle import _until

BOUND = 3
NAMES = tuple(f"d{number}" for number in range(BOUND + 3))


@pytest.fixture(autouse=True)
def bound(monkeypatch) -> None:
    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", server_tests.StubEmbedder)
    monkeypatch.setattr(server_module, "MAX_SESSIONS", BOUND, raising=False)


@pytest.fixture()
def tree(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "tree"
    for name in NAMES:
        (root / name).mkdir(parents=True)
        (root / name / "app.py").write_text(f"def config_of_{name}():\n    pass\n")
    return root


@pytest.fixture()
def settings() -> Settings:
    return Settings(git=False, refresh_seconds=0, mcp_idle_seconds=0)


@pytest.fixture(params=[False, True], ids=["stdio", "http"])
def tools(request, settings: Settings, tree: Path):
    made = IshTools(settings, tree, over_http=request.param)
    made._session_for(tree).index()
    yield made
    made.close()


def _search(tools: IshTools, root: Path) -> str:
    with tools.calling():
        return tools.search({"query": "config", "path": str(root)})


def _search_each(tools: IshTools, tree: Path, names=NAMES[1:]) -> None:
    for name in names:
        assert f"config_of_{name}" in _search(tools, tree / name)


class TestTheBound:
    """Verify the sessions past the bound close, the oldest use first."""

    def test_a_server_keeps_no_more_sessions_than_the_bound(
        self, tools: IshTools, tree: Path
    ) -> None:
        _search(tools, tree / "d0")
        first = tools._by_root[tree / "d0"]
        _search_each(tools, tree)
        assert len(tools._by_root) == BOUND
        assert tree / "d0" not in tools._by_root
        assert first._search is None

    def test_the_session_of_the_served_tree_stays_open(
        self, tools: IshTools, tree: Path
    ) -> None:
        """It holds the files that ask_warm parsed, which cost minutes."""
        own = tools._by_root[tree]
        _search_each(tools, tree)
        assert tools._by_root[tree] is own
        assert len(tools._by_root) == BOUND

    def test_a_session_used_again_outlives_an_older_use(
        self, tools: IshTools, tree: Path
    ) -> None:
        _search_each(tools, tree, ("d0", "d1", "d0", "d2"))
        assert set(tools._by_root) == {tree, tree / "d0", tree / "d2"}

    def test_a_closed_tree_answers_when_it_is_named_again(
        self, tools: IshTools, tree: Path
    ) -> None:
        _search_each(tools, tree)
        assert tree / "d1" not in tools._by_root
        assert "config_of_d1" in _search(tools, tree / "d1")

    def test_the_watch_of_a_closed_session_ends(
        self, settings: Settings, tree: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(bootstrap, "refresh_indexes", lambda *a, **k: [])
        tools = IshTools(replace(settings, refresh_seconds=3600), tree)
        try:
            tools._session_for(tree).index()
            _search(tools, tree / "d0")
            watcher = tools._threads[tree / "d0"]
            _search_each(tools, tree)
            assert _until(lambda: not watcher.is_alive())
            assert watcher not in tools._watchers
            assert len(tools._watchers) == len(tools._watched) == BOUND - 1
            assert set(tools._asked) == set(tools._watched)
        finally:
            tools.close()


class TestASessionInUse:
    """Verify no session closes while something uses it."""

    def test_a_session_of_a_call_under_way_stays_open(
        self, tools: IshTools, tree: Path
    ) -> None:
        """The calls of other users end while this one runs."""
        with tools.calling():
            tools.search({"query": "config", "path": str(tree / "d0")})
            taken = tools._by_root[tree / "d0"]
            others = threading.Thread(target=_search_each, args=(tools, tree))
            others.start()
            others.join(30)
            assert tools._by_root[tree / "d0"] is taken
            assert taken._search is not None
            assert len(tools._by_root) == BOUND
        _search_each(tools, tree, ("d1", "d2"))
        assert tree / "d0" not in tools._by_root

    def test_a_session_of_an_open_chat_stays_open(
        self, settings: Settings, tree: Path, monkeypatch
    ) -> None:
        """A chat goes on only with the session that it started on."""
        model = server_tests.TestChat.Model()
        monkeypatch.setattr(bootstrap, "build_language_model", lambda s, **_: model)
        tools = IshTools(settings, tree)
        chat = next(tool.handler for tool in tools.tools() if tool.name == "chat")
        try:
            tools._session_for(tree).index()
            place = {"path": str(tree / "d0")}
            first = json.loads(chat({"question": "which config?", **place}))
            _search_each(tools, tree)
            assert tree / "d0" in tools._by_root
            more = chat({"question": "and then?", "chat": first["chat"], **place})
            assert json.loads(more)["chat"] == first["chat"]
        finally:
            tools.close()

    def test_a_refresh_under_way_keeps_its_session_until_it_ends(
        self, settings: Settings, tree: Path, monkeypatch
    ) -> None:
        begun, held = threading.Event(), threading.Event()

        def slow(*args, **kwargs) -> None:
            begun.set()
            held.wait(30)

        monkeypatch.setattr(bootstrap, "refresh_indexes", slow)
        tools = IshTools(settings, tree)
        try:
            tools._session_for(tree).index()
            with tools.calling():
                tools.refresh({"path": str(tree / "d0")})
            assert begun.wait(5)
            refreshed = tools._by_root[tree / "d0"]
            _search_each(tools, tree, NAMES[1:BOUND])
            _search_each(tools, tree, NAMES[BOUND:])
            assert tools._by_root[tree / "d0"] is refreshed
            held.set()
            assert _until(lambda: tree / "d0" not in tools._progress)
            _search_each(tools, tree, ("d1", "d2"))
            assert _until(lambda: not tools._in_use[tree / "d0"])
            _search_each(tools, tree, ("d3", "d4"))
            assert tree / "d0" not in tools._by_root
        finally:
            held.set()
            tools.close()

    def test_a_refresh_that_waits_to_start_is_not_lost(
        self, settings: Settings, tree: Path, monkeypatch
    ) -> None:
        """A watch waits for the watch that a release could not stop."""
        rounds: list[Path] = []
        monkeypatch.setattr(
            bootstrap, "refresh_indexes", lambda s, root, **_: rounds.append(root)
        )
        held = threading.Event()
        previous = threading.Thread(target=held.wait, args=(30,), daemon=True)
        previous.start()
        tools = IshTools(settings, tree)
        try:
            tools._session_for(tree).index()
            tools._stopped[tree / "d0"] = previous
            with tools.calling():
                tools.refresh({"path": str(tree / "d0")})
            _search_each(tools, tree)
            assert rounds == []
            held.set()
            assert _until(lambda: rounds == [tree / "d0"])
        finally:
            held.set()
            tools.close()

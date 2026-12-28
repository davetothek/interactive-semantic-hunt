"""Test the bound of the sessions that a server keeps open.

Each directory that a client names gets a session: four open files for
each index it reads. A server that kept each of them for good ran out of
descriptors.
"""

import json
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces.mcp import server as server_module
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.aged import daemon_of_the_test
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

    def test_a_tree_named_again_tells_the_daemon_once_a_minute(
        self, tools: IshTools, tree: Path
    ) -> None:
        """Its new session reads the same index."""
        _search(tools, tree / "d0")
        _search_each(tools, tree)
        assert tree / "d0" not in tools._by_root
        _search(tools, tree / "d0")
        tools.close()
        assert daemon_of_the_test().watched == [[tree]]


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

    def test_a_refresh_in_memory_keeps_its_session_until_it_ends(
        self, settings: Settings, tree: Path, monkeypatch
    ) -> None:
        begun, held = threading.Event(), threading.Event()
        real = Ish.refresh

        def slow(session: Ish, *given) -> int:
            if threading.current_thread().name == "ish-in-memory":
                begun.set()
                assert held.wait(30)
            return real(session, *given)

        monkeypatch.setattr(Ish, "refresh", slow)
        tools = IshTools(replace(settings, no_cache=True), tree)
        try:
            with tools.calling():
                tools.refresh({"path": str(tree / "d0")})
            assert begun.wait(30)
            refreshed = tools._by_root[tree / "d0"]
            _search_each(tools, tree)
            assert tools._by_root[tree / "d0"] is refreshed
            held.set()
            assert _until(lambda: not tools._in_use[tree / "d0"], 30)
            _search_each(tools, tree, ("d1", "d2", "d3"))
            assert tree / "d0" not in tools._by_root
            assert tools._in_memory.keys() == tools._by_root.keys()
        finally:
            held.set()
            tools.close()

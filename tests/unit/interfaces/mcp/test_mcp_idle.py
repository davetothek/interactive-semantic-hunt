"""Test the idle release of ish-mcp, and the watch that follows the calls.

A host keeps its server for days. One machine held seven, each with the
mapped matrices of its indexes and a watch that walked every tree twice
a minute while nobody asked.
"""

import os
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application import refresh
from ish.application.progress import HELD, Progress
from ish.interfaces.mcp import server as server_module
from ish.interfaces.mcp.server import RELEASE_RETRY_SECONDS, IshTools
from ish.interfaces.threads import USER_THREAD_VARIABLES
from ish.settings import Settings, load_settings
from tests.unit.interfaces.mcp.test_mcp_server import StubEmbedder


class Clock:
    """A clock that moves only when a test moves it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def stub_backend(monkeypatch):
    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubEmbedder)


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "app.py").write_text("def load_config():\n    return {}\n")
    return tree.resolve()


@pytest.fixture()
def settings() -> Settings:
    """Settings that keep the index in the data directory of the test.

    A refresh reads the config beside each tree again, and a cache_dir
    set here would not reach it.
    """
    return Settings(git=False, refresh_seconds=0, mcp_idle_seconds=600)


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def trimmed() -> list[int]:
    return []


@pytest.fixture()
def tools(settings: Settings, project: Path, clock: Clock, trimmed: list[int]):
    made = IshTools(
        settings, project, clock=clock, trim=lambda: trimmed.append(1) or True
    )
    made._session_for(project).index()
    yield made
    made.close()


def _search(tools: IshTools, project: Path) -> str:
    with tools.calling():
        return tools.search({"query": "config", "path": str(project)})


def _until(ready, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while not ready() and time.monotonic() < deadline:
        time.sleep(0.01)
    return ready()


class TestIdleRelease:
    """Verify an idle server closes its indexes, and the next call opens them."""

    def test_nothing_is_released_before_a_call(self, tools: IshTools) -> None:
        assert tools.release_if_idle() is None

    def test_the_indexes_stay_open_until_the_idle_time(
        self, tools: IshTools, project: Path, clock: Clock
    ) -> None:
        _search(tools, project)
        clock.now += 100
        assert tools.release_if_idle() == 500
        assert tools._by_root[project]._search is not None

    def test_an_idle_server_closes_each_session_and_keeps_it(
        self, tools: IshTools, project: Path, clock: Clock, trimmed: list[int]
    ) -> None:
        """A chat holds its session, so the object stays and opens again."""
        _search(tools, project)
        session = tools._by_root[project]
        clock.now += 601
        assert tools.release_if_idle() is None
        assert session._search is None
        assert tools._by_root[project] is session
        assert trimmed == [1]

    def test_the_next_call_opens_the_index_again(
        self, tools: IshTools, project: Path, clock: Clock
    ) -> None:
        _search(tools, project)
        clock.now += 601
        tools.release_if_idle()
        assert "load_config" in _search(tools, project)
        assert tools._by_root[project]._search is not None

    def test_a_release_happens_once_until_the_next_call(
        self, tools: IshTools, project: Path, clock: Clock, trimmed: list[int]
    ) -> None:
        _search(tools, project)
        clock.now += 601
        tools.release_if_idle()
        clock.now += 601
        assert tools.release_if_idle() is None
        assert trimmed == [1]

    def test_a_call_under_way_holds_the_release(
        self, tools: IshTools, project: Path, clock: Clock
    ) -> None:
        with tools.calling():
            tools.search({"query": "config", "path": str(project)})
            clock.now += 1000
            assert tools.release_if_idle() == 600
        assert tools._by_root[project]._search is not None

    def test_a_refresh_under_way_holds_the_release(
        self, tools: IshTools, project: Path, clock: Clock
    ) -> None:
        """A refresh writes to the index that a release would close."""
        _search(tools, project)
        clock.now += 601
        tools._progress[project] = "Reading 3 of 9 files"
        assert tools.release_if_idle() == RELEASE_RETRY_SECONDS
        assert tools._by_root[project]._search is not None

    def test_a_release_keeps_the_session_brought_up_to_date(
        self, tools: IshTools, project: Path, clock: Clock
    ) -> None:
        """The next question must not refresh the tree on its way."""
        _search(tools, project)
        clock.now += 601
        tools.release_if_idle()
        assert tools._by_root[project]._indexed

    def test_each_tool_counts_its_call(
        self, tools: IshTools, project: Path, clock: Clock
    ) -> None:
        """The host reaches the tools through the handlers that tools() gives."""
        search = next(t for t in tools.tools() if t.name == "search_code")
        clock.now += 50
        assert "load_config" in search.handler({"query": "config"})
        assert tools._holding
        assert tools._running == 0
        assert tools._last_call == clock.now


class TestStatusPoll:
    """Verify a poll of index_status keeps no server awake.

    The status bar of VS Code polls index_status, so a poll that counted
    as a call kept the indexes of that server open for good.
    """

    def _status(self, tools: IshTools) -> str:
        status = next(t for t in tools.tools() if t.name == "index_status")
        return status.handler({})

    def test_a_poll_keeps_the_idle_time(
        self, tools: IshTools, project: Path, clock: Clock
    ) -> None:
        _search(tools, project)
        called = tools._last_call
        clock.now += 500
        assert "chunks" in self._status(tools)
        assert tools._last_call == called
        clock.now += 101
        assert tools.release_if_idle() is None
        assert tools._by_root[project]._search is None

    def test_a_poll_after_a_release_is_released_again(
        self, tools: IshTools, project: Path, clock: Clock
    ) -> None:
        _search(tools, project)
        clock.now += 601
        tools.release_if_idle()
        self._status(tools)
        assert tools._holding
        assert tools.release_if_idle() is None
        assert tools._by_root[project]._search is None

    def test_a_poll_starts_no_watch_and_no_refresh(
        self, settings: Settings, project: Path
    ) -> None:
        tools = IshTools(replace(settings, refresh_seconds=30), project)
        try:
            tools._session_for(project).index()
            self._status(tools)
            assert tools._watched == {}
            assert tools._asked == {}
        finally:
            tools.close()


class Recording(StubEmbedder):
    """The stub embedder, which names the thread of each document batch."""

    threads: list[str] = []

    def embed_documents(self, texts):
        Recording.threads.append(threading.current_thread().name)
        return super().embed_documents(texts)


class TestTheFirstCallAfterARelease:
    """Verify the first call after a release embeds nothing on its way.

    The release closed each session, and that reset the flag that the
    session was brought up to date. The next search refreshed the tree
    on the thread of the call, and the watch refreshed it again: 605 ms
    with a fake embedder, minutes with a real one.
    """

    def test_the_watch_embeds_what_changed_and_the_call_does_not(
        self, settings: Settings, project: Path, clock: Clock, monkeypatch
    ) -> None:
        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", Recording)
        Recording.threads = []
        tools = IshTools(
            replace(settings, refresh_seconds=3600), project, clock=clock, trim=bool
        )
        try:
            tools._session_for(project).index()
            _search(tools, project)
            clock.now += 601
            tools.release_if_idle()
            (project / "late.py").write_text("def load_more_config():\n    return 1\n")
            Recording.threads = []
            _search(tools, project)
            caller = threading.current_thread().name
            assert caller not in Recording.threads
            assert _until(lambda: "load_more_config" in _search(tools, project))
            assert Recording.threads
            assert all(name.startswith("ish-refresh") for name in Recording.threads)
        finally:
            tools.close()


class TestIdleThread:
    """Verify the thread that releases the indexes on its own."""

    def test_the_thread_releases_an_idle_server(
        self, settings: Settings, project: Path
    ) -> None:
        ticks = iter(range(0, 10**9, 1000))
        tools = IshTools(
            settings, project, clock=lambda: float(next(ticks)), trim=lambda: False
        )
        try:
            tools._session_for(project).index()
            _search(tools, project)
            assert _until(lambda: not tools._holding)
            assert tools._by_root[project]._search is None
            # The thread waits for the next call, and releases it too.
            _search(tools, project)
            assert _until(lambda: not tools._holding)
        finally:
            tools.close()
        assert tools._idle is not None
        assert not tools._idle.is_alive()

    def test_the_thread_starts_once(self, tools: IshTools, project: Path) -> None:
        _search(tools, project)
        first = tools._idle
        _search(tools, project)
        assert first is not None and tools._idle is first

    def test_no_thread_starts_when_the_setting_is_0(
        self, settings: Settings, project: Path
    ) -> None:
        tools = IshTools(replace(settings, mcp_idle_seconds=0), project)
        try:
            with tools.calling():
                pass
            assert tools._idle is None
        finally:
            tools.close()

    def test_no_thread_starts_for_an_index_in_memory(
        self, settings: Settings, project: Path
    ) -> None:
        """A release would lose the index, and the next call would build it again."""
        tools = IshTools(replace(settings, no_cache=True), project)
        try:
            with tools.calling():
                pass
            assert tools._idle is None
        finally:
            tools.close()


class TestWatchFollowsTheCalls:
    """Verify the watch walks no tree while nobody asks.

    The watch of seven trees re-walked them every 30 s with no call, 9.9 s
    of CPU in 10 idle minutes.
    """

    @pytest.fixture()
    def rounds(self, monkeypatch) -> list[int]:
        found: list[int] = []
        monkeypatch.setattr(
            bootstrap, "refresh_indexes", lambda *a, **k: found.append(1)
        )
        return found

    @pytest.fixture()
    def watching(self, settings: Settings, project: Path, clock: Clock):
        made = IshTools(
            replace(settings, refresh_seconds=1), project, clock=clock, trim=bool
        )
        made._session_for(project).index()
        yield made
        made.close()

    def test_a_watch_with_no_call_since_its_round_waits(
        self, watching: IshTools, project: Path, rounds: list[int]
    ) -> None:
        _search(watching, project)
        assert _until(lambda: project in watching._dozing)
        assert rounds == [1]

    def test_a_call_wakes_a_waiting_watch(
        self, watching: IshTools, project: Path, rounds: list[int]
    ) -> None:
        _search(watching, project)
        assert _until(lambda: project in watching._dozing)
        _search(watching, project)
        assert _until(lambda: len(rounds) == 2)

    def test_a_release_stops_the_watch(
        self, watching: IshTools, project: Path, clock: Clock, rounds: list[int]
    ) -> None:
        _search(watching, project)
        [thread] = watching._watchers
        clock.now += 601
        watching.release_if_idle()
        assert watching._watched == {}
        assert not thread.is_alive()
        assert project in watching._dozing

    def test_a_call_after_a_release_refreshes_at_once(
        self, watching: IshTools, project: Path, clock: Clock, rounds: list[int]
    ) -> None:
        """A tree read after a long idle comes up to date behind the call."""
        _search(watching, project)
        clock.now += 601
        watching.release_if_idle()
        rounds.clear()
        watching._settings = replace(watching._settings, refresh_seconds=3600)
        _search(watching, project)
        assert _until(lambda: rounds == [1])

    def test_a_watch_a_release_stopped_opens_no_index(
        self, watching: IshTools, project: Path
    ) -> None:
        """A round that outlived the release must not undo it."""
        session = watching._session_for(project)
        session.close()
        watching._refresh_once(project)
        assert session._search is None

    def test_a_watch_that_only_answers_requests_never_waits_for_a_call(
        self, tools: IshTools, project: Path, rounds: list[int]
    ) -> None:
        """With refresh_seconds 0, only refresh_index wakes the watch."""
        tools.refresh({"path": str(project)})
        assert _until(lambda: rounds == [1])
        assert project not in tools._dozing

    def test_a_release_keeps_the_request_that_met_a_held_index(
        self, tools: IshTools, project: Path, clock: Clock, monkeypatch
    ) -> None:
        """The next call then refreshes, with no interval too."""
        rounds: list[int] = []

        def passes(settings, root, on_progress, **_options) -> None:
            rounds.append(1)
            on_progress(Progress(HELD))

        monkeypatch.setattr(bootstrap, "refresh_indexes", passes)
        monkeypatch.setattr(refresh, "FIRST_LOOK_SECONDS", 3600)
        monkeypatch.setattr(refresh, "LONGEST_LOOK_SECONDS", 3600)
        with tools.calling():
            tools.refresh({"path": str(project)})
        assert _until(lambda: rounds == [1] and project not in tools._progress)
        clock.now += 601
        tools.release_if_idle()
        assert "refreshing: no" in tools.index_status({"path": str(project)})
        _search(tools, project)
        assert _until(lambda: len(rounds) == 2)


class TestHeap:
    """Verify the free memory goes back where the C library offers it."""

    class Libc:
        def __init__(self) -> None:
            self.asked: list[int] = []

        def malloc_trim(self, pad: int) -> int:
            self.asked.append(pad)
            return 1

    def test_glibc_trims(self) -> None:
        libc = self.Libc()
        assert server_module.trim_heap(lambda: libc) is True
        assert libc.asked == [0]

    def test_a_library_with_no_trim_keeps_its_memory(self) -> None:
        assert server_module.trim_heap(lambda: object()) is False

    def test_a_library_that_does_not_load_keeps_its_memory(self) -> None:
        def missing():
            raise OSError("no C library")

        assert server_module.trim_heap(missing) is False

    def test_the_library_of_this_process_never_fails(self) -> None:
        assert server_module.trim_heap() in (True, False)


class TestBlasThreads:
    """Verify the server loads numpy with the cap as it starts."""

    def test_the_server_loads_numpy_as_it_starts(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        import io
        import sys

        for name in USER_THREAD_VARIABLES:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        monkeypatch.setattr(sys, "stdout", io.StringIO())
        assert server_module.main([]) == 0
        assert "OPENBLAS_NUM_THREADS" not in os.environ
        assert "numpy" in sys.modules


class TestAWatchThatOutlivesTheRelease:
    """Verify the next watch of a tree waits for one a release could not stop."""

    def test_two_rounds_of_one_tree_never_run_at_once(
        self, settings: Settings, project: Path, clock: Clock, monkeypatch
    ) -> None:
        monkeypatch.setattr(server_module, "WATCH_STOP_SECONDS", 0.01)
        held = threading.Event()
        running: list[int] = []
        most: list[int] = []

        def slow(*args, **kwargs) -> None:
            running.append(1)
            most.append(len(running))
            held.wait(5)
            running.pop()

        monkeypatch.setattr(bootstrap, "refresh_indexes", slow)
        tools = IshTools(
            replace(settings, refresh_seconds=3600), project, clock=clock, trim=bool
        )
        try:
            tools._session_for(project).index()
            tools.refresh({"path": str(project)})
            assert _until(lambda: running == [1])
            with tools._gate:
                tools._release()
            assert project in tools._stopped
            _search(tools, project)
            held.set()
            assert _until(lambda: len(most) == 2)
            assert max(most) == 1
            assert _until(lambda: project not in tools._progress)
        finally:
            held.set()
            tools.close()


class TestGate:
    """Verify a call waits while a release runs."""

    def test_a_call_waits_for_the_gate(self, tools: IshTools) -> None:
        entered = threading.Event()

        def call() -> None:
            with tools.calling():
                entered.set()

        with tools._gate:
            thread = threading.Thread(target=call, daemon=True)
            thread.start()
            assert not entered.wait(0.05)
        thread.join(5)
        assert entered.is_set()


class TestAWatchTakesTheIndexFromTheFiles:
    """The host of a server gives it an environment, and each host another one."""

    def test_a_variable_does_not_choose_the_model_of_the_index(
        self, project: Path, monkeypatch, caplog
    ) -> None:
        config = project / ".ish" / "config.toml"
        config.parent.mkdir()
        config.write_text('model = "of-the-tree"\n')
        monkeypatch.setenv("ISH_MODEL", "of-the-host")
        built: list[str] = []

        def build(settings: Settings) -> StubEmbedder:
            built.append(settings.model)
            return StubEmbedder()

        monkeypatch.setattr(bootstrap, "build_embedder", build)
        made = IshTools(load_settings(start=project), project)
        made._builds.add(project)
        made._refresh_once(project)
        made._refresh_once(project)
        assert built == ["of-the-tree", "of-the-tree"]
        assert (
            caplog.messages.count(
                f"ISH_MODEL does not change a stored index. Set model in {config}."
            )
            == 1
        )

    def test_a_config_nobody_can_read_stops_no_other_tree(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        monkeypatch.setattr(bootstrap, "build_embedder", lambda s: StubEmbedder())
        root = tmp_path.resolve() / "parent"
        for name in ("a", "b", "c"):
            (root / name).mkdir(parents=True)
            (root / name / "one.py").write_text("def one():\n    pass\n")
            bootstrap.refresh_indexes(
                load_settings(start=root), root / name, create=True
            )
            (root / name / "two.py").write_text("def two():\n    pass\n")
        config = root / "a" / "ish.toml"
        config.write_text("max_chunks = = 3\n")
        made = IshTools(load_settings(start=root), root)
        for _round in range(2):
            made._refresh_once(root)
        catalog = bootstrap.catalog(Settings())
        held = {n: bootstrap.count_index(catalog.path_for(root / n)) for n in "abc"}
        assert held == {"a": 1, "b": 2, "c": 2}
        (said,) = caplog.messages
        assert said.startswith(f"Cannot refresh {root / 'a'}: Cannot parse {config}: ")

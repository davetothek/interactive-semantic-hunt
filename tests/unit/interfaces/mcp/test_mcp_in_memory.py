"""Test ish-mcp with its index in memory, which no daemon refreshes."""

import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.progress import READ, Progress
from ish.interfaces import heartbeat
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.aged import daemon_of_the_test, join_uses
from tests.unit.interfaces.mcp.test_mcp_idle import Clock
from tests.unit.interfaces.mcp.test_mcp_server import StubEmbedder


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text("def load_config():\n    return {}\n")
    return tmp_path


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def tools(project: Path, tmp_path_factory, clock: Clock, monkeypatch):
    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubEmbedder)
    cache = str(tmp_path_factory.mktemp("idx"))
    settings = Settings(
        git=False,
        no_cache=True,
        cache_dir=cache,
        refresh_seconds=30,
        mcp_idle_seconds=0,
    )
    made = IshTools(settings, project, clock=clock)
    yield made
    made.close()


class TestAnIndexInMemoryBesideAServer:
    """The server left an index in memory to an ish-daemon that cannot fill it."""

    @pytest.fixture()
    def kept(self, project: Path, tools: IshTools) -> heartbeat.Status:
        status = heartbeat.Status(
            tree=project.resolve(),
            pid=4242,
            updated=time.time(),
            refreshing="Embedded 8 of 16 chunks",
            index=Path(tools._settings.cache_dir).resolve(),
        )
        heartbeat.write(heartbeat.status_for(project), status)
        return status

    def test_a_search_finds_and_the_status_names_no_server(
        self, tools: IshTools, project: Path, kept
    ) -> None:
        found = tools.search({"query": "config", "path": str(project)})
        assert "load_config" in found
        shown = tools.index_status({"path": str(project)})
        assert "kept by" not in shown
        assert "refreshing: no" in shown

    def test_a_look_after_the_interval_brings_an_edit_into_view(
        self, tools: IshTools, project: Path, kept, clock, monkeypatch
    ) -> None:
        """A refresh of the stored indexes fills no index that a search reads."""
        stored: list[int] = []
        monkeypatch.setattr(
            bootstrap, "refresh_indexes", lambda *a, **k: stored.append(1)
        )
        tools.search({"query": "config", "path": str(project)})
        (project / "late.py").write_text("def late_config():\n    pass\n")
        clock.now += 29
        found = tools.search({"query": "late_config", "path": str(project)})
        assert "late.py" not in found
        clock.now += 1
        found = tools.search({"query": "late_config", "path": str(project)})
        assert "late.py" in found
        assert stored == []

    def test_a_refresh_request_stays_here(
        self, tools: IshTools, project: Path, kept
    ) -> None:
        said = tools.refresh({"path": str(project)})
        assert said == f"Refreshing {project.resolve()} in the background."
        assert not heartbeat.nudge_for(project).exists()


def test_the_status_counts_an_edit_that_keeps_the_number_of_chunks(
    tools: IshTools, project: Path, clock
) -> None:
    tools.search({"query": "config"})
    assert "languages: 1 python" in tools.index_status({})
    (project / "app.py").unlink()
    (project / "app.md").write_text("# Config\n\nText.\n")
    clock.now += 30
    tools.search({"query": "config"})
    assert "languages: 1 markdown" in tools.index_status({})


class TestTheRefreshOfAnIndexInMemory:
    """It runs in this process, so nothing that a call reads may wait for it."""

    def test_it_asks_no_daemon(self, tools: IshTools, project: Path) -> None:
        tools.search({"query": "config"})
        tools.refresh({})
        tools.index_status({})
        tools.close()
        join_uses()
        daemon = daemon_of_the_test()
        assert daemon.watched == daemon.asked == []
        assert not daemon.starts

    def test_requests_during_one_give_one_more(
        self, tools: IshTools, project: Path, monkeypatch
    ) -> None:
        begun, go_on, rounds = threading.Event(), threading.Event(), []
        real = Ish.refresh

        def slow(session: Ish, *given) -> int:
            rounds.append(threading.current_thread().name)
            begun.set()
            assert go_on.wait(30)
            return real(session, *given)

        tools.search({"query": "config"})
        monkeypatch.setattr(Ish, "refresh", slow)
        (project / "late.py").write_text("def late_config():\n    pass\n")
        try:
            tools.refresh({})
            assert begun.wait(30)
            for _ in range(5):
                tools.refresh({})
            # What the index holds answers beside the refresh.
            assert "refreshing: starting" in tools.index_status({})
            assert "load_config" in tools.search({"query": "config"})
        finally:
            go_on.set()
        tools._in_memory[project.resolve()].close()
        assert rounds == ["ish-in-memory"] * 2
        assert "late.py" in tools.search({"query": "late_config"})
        assert "refreshing: no" in tools.index_status({})

    def test_a_failed_one_keeps_the_index_and_warns(
        self, tools: IshTools, clock, monkeypatch, caplog
    ) -> None:
        tools.search({"query": "config"})

        def fail(_session: Ish, *_given) -> int:
            raise OSError("The disk is gone.")

        with monkeypatch.context() as broken:
            broken.setattr(Ish, "refresh", fail)
            clock.now += 30
            assert "load_config" in tools.search({"query": "config"})
        assert "The disk is gone." in caplog.text
        shown = tools.index_status({})
        assert "refreshing: no" in shown
        assert "  problem  : The disk is gone.\n" in shown
        clock.now += 30
        tools.search({"query": "config"})
        assert "problem  :" not in tools.index_status({})

    @pytest.mark.parametrize("seconds", [0, 30])
    def test_a_first_one_that_failed_is_no_problem_once_a_search_fills_it(
        self, tools: IshTools, project: Path, monkeypatch, seconds: int
    ) -> None:
        settings = replace(tools._settings, refresh_seconds=seconds)
        monkeypatch.setattr(tools, "_settings", settings)

        def fail(_session: Ish, *_given) -> int:
            raise TimeoutError

        with monkeypatch.context() as broken:
            broken.setattr(Ish, "refresh", fail)
            tools.refresh({})
            tools._in_memory[project.resolve()].close()
            # An error with no text gives its name.
            assert "  problem  : TimeoutError\n" in tools.index_status({})
            with pytest.raises(TimeoutError):
                tools.search({"query": "config"})
            assert "  problem  : TimeoutError\n" in tools.index_status({})
        assert "load_config" in tools.search({"query": "config"})
        assert "problem  :" not in tools.index_status({})

    def test_a_first_one_that_stopped_halfway_stays_a_problem(
        self, tools: IshTools, project: Path, monkeypatch
    ) -> None:
        """The index then holds some chunks, and not all."""
        (project / "late.py").write_text("def late_config():\n    pass\n")
        texts = []

        def embed(self, given):
            texts.extend(given)
            if len(texts) > 1:
                raise RuntimeError("The embedder is down.")
            return [[1.0, 0.0]] * len(given)

        monkeypatch.setattr(StubEmbedder, "embed_documents", embed)
        monkeypatch.setattr("ish.application.index.BATCH_CHARS", 1)
        tools.refresh({})
        tools._in_memory[project.resolve()].close()
        shown = tools.index_status({})
        assert "  chunks   : 1\n" in shown
        assert "  problem  : The embedder is down.\n" in shown

    def test_its_step_shows_in_the_status(
        self, tools: IshTools, project: Path, monkeypatch
    ) -> None:
        shown = []

        def steps(_session: Ish, on_progress) -> int:
            on_progress(Progress(READ, 3, 9))
            shown.append(tools.index_status({}))
            return 1

        tools.search({"query": "config"})
        monkeypatch.setattr(Ish, "refresh", steps)
        tools.refresh({})
        tools.close()
        assert "  refreshing: Reading 3 of 9 files\n" in shown[0]

    def test_a_search_during_the_first_one_waits_for_it(
        self, tools: IshTools, monkeypatch
    ) -> None:
        """The index holds nothing before it, so no answer comes from it."""
        begun, looks, go_on = threading.Event(), threading.Event(), threading.Event()
        real, found = Ish.refresh, []

        def slow(session: Ish, *given) -> int:
            begun.set()
            assert go_on.wait(30)
            return real(session, *given)

        monkeypatch.setattr(Ish, "refresh", slow)
        tools.refresh({})
        assert begun.wait(30)
        begun.clear()
        memory = tools._in_memory[tools._root]
        running = memory._running

        class Told:
            """The lock of the refresh, which says that the search came to it."""

            def acquire(self, *given, **named) -> bool:
                looks.set()
                return running.acquire(*given, **named)

            release = staticmethod(running.release)

        memory._running = Told()
        search = threading.Thread(
            target=lambda: found.append(tools.search({"query": "config"}))
        )
        search.start()
        try:
            assert looks.wait(30)
            assert not found
        finally:
            go_on.set()
        search.join(30)
        assert "load_config" in found[0]
        assert not begun.is_set()


def test_a_client_over_http_reads_no_reason_of_a_failed_refresh(
    project: Path, clock: Clock, monkeypatch
) -> None:
    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubEmbedder)
    settings = Settings(git=False, no_cache=True, refresh_seconds=30)
    tools = IshTools(settings, project, over_http=True, clock=clock)
    try:
        tools.search({"query": "config"})
        tools._in_memory[tools._root].failed = "The disk is gone."
        assert "problem  :" not in tools.index_status({})
    finally:
        tools.close()


def test_with_no_interval_only_a_request_refreshes(
    tools: IshTools, project: Path, clock: Clock, monkeypatch
) -> None:
    monkeypatch.setattr(tools, "_settings", replace(tools._settings, refresh_seconds=0))
    tools.search({"query": "config"})
    (project / "late.py").write_text("def late_config():\n    pass\n")
    clock.now += 86_400
    assert "late.py" not in tools.search({"query": "late_config"})
    tools.refresh({})
    tools._in_memory[project.resolve()].close()
    assert "late.py" in tools.search({"query": "late_config"})

"""Test ish-mcp with its index in memory, beside a live ish-daemon of the tree."""

import time
from pathlib import Path

import pytest

from ish import bootstrap
from ish.interfaces import heartbeat
from ish.interfaces.mcp.server import IshTools
from ish.settings import Settings
from tests.unit.interfaces.mcp.test_mcp_server import StubEmbedder


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "app.py").write_text("def load_config():\n    return {}\n")
    return tmp_path


@pytest.fixture()
def tools(project: Path, tmp_path_factory, monkeypatch):
    monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubEmbedder)
    cache = str(tmp_path_factory.mktemp("idx"))
    made = IshTools(Settings(git=False, no_cache=True, cache_dir=cache), project)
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

    def test_a_round_of_the_watch_brings_an_edit_into_view(
        self, tools: IshTools, project: Path, kept, monkeypatch
    ) -> None:
        """A refresh of the stored indexes fills no index that a search reads."""
        stored: list[int] = []
        monkeypatch.setattr(
            bootstrap, "refresh_indexes", lambda *a, **k: stored.append(1)
        )
        root = project.resolve()
        tools.search({"query": "config", "path": str(project)})
        assert root in tools._watched
        (project / "late.py").write_text("def late_config():\n    pass\n")
        tools._refresh_once(root)
        found = tools.search({"query": "late_config", "path": str(project)})
        assert "late.py" in found
        assert stored == []

    def test_a_refresh_request_stays_here(
        self, tools: IshTools, project: Path, kept
    ) -> None:
        said = tools.refresh({"path": str(project)})
        assert said == f"Refreshing {project.resolve()} in the background."
        assert not heartbeat.nudge_for(project).exists()

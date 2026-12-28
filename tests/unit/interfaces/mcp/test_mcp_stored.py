"""Test that ``ish-mcp`` refreshes a stored index itself, before its first answer."""

import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.vector_store.sqlite._schema import MIGRATES_FROM
from ish.application.ports.language_model import Passage, Reply
from ish.application.ports.vector_store import StoreTooOld, StoreUnwritable
from ish.interfaces import heartbeat
from ish.interfaces.mcp.server import IshTools
from ish.settings import Settings
from tests.aged import daemon_of_the_test, indexed, old_tree, write
from tests.config_files import of_the_user
from tests.paused_refresh import StubEmbedder

__all__ = ["old_tree"]


class Model:
    """Answer with the path of each source."""

    model_name = "fake-model"

    def answer(self, _question, sources, **_named) -> Reply:
        cited = tuple(source.id for source in sources)
        return Reply(passages=(Passage("It is here", cited),), covered=True)

    def step(self, question, sources, *_given, **_named) -> Reply:
        return self.answer(question, sources)


@pytest.fixture()
def tools(old_tree: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(bootstrap, "build_language_model", lambda _s, **_n: Model())
    made = IshTools(Settings(refresh_seconds=0), old_tree)
    yield made
    made.close()


@pytest.mark.parametrize(
    ("tool", "given"),
    [
        ("search", {"query": "second"}),
        ("ask", {"question": "second"}),
        ("chat", {"question": "second"}),
        ("sources", {"query": "second"}),
        ("read_file", {"file": "second.py"}),
    ],
)
def test_the_first_answer_has_the_last_edit(
    tools: IshTools, old_tree: Path, tool: str, given: dict[str, str]
) -> None:
    write(old_tree, "second")
    assert "second.py" in str(getattr(tools, tool)(given))
    daemon = daemon_of_the_test()
    assert daemon.watched == daemon.asked == []


@pytest.mark.parametrize("tool", ["search", "listing", "about", "index_status"])
def test_an_index_with_older_tables_answers(
    tools: IshTools, old_tree: Path, tool: str
) -> None:
    """Nobody else converts it, because this server asks no daemon."""
    index = bootstrap.catalog(Settings()).path_for(old_tree)
    with closing(sqlite3.connect(index)) as db, db:
        db.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
    said = str(getattr(tools, tool)({"query": "first", "kind": "types"}))
    assert "older ish" not in said
    assert "first.py" in str(tools.search({"query": "first"}))
    assert json.loads(tools.about({}))["here"]["chunks"] == 1


def _of_the_last_ish(tree: Path) -> None:
    """Give the index of *tree* the tables that this ish converts in place."""
    index = bootstrap.catalog(Settings()).path_for(tree)
    with closing(sqlite3.connect(index)) as db, db:
        db.execute(
            "UPDATE meta SET value = ? WHERE key = 'schema_version'", (MIGRATES_FROM,)
        )


@pytest.mark.parametrize("tool", ["listing", "about", "index_status", "index_exists"])
def test_a_count_of_such_an_index_embeds_no_edit(
    tools: IshTools, old_tree: Path, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client polls the status, and an embedder that is down must not stop it."""
    _of_the_last_ish(old_tree)
    write(old_tree, "second")
    monkeypatch.setattr(StubEmbedder, "embed_documents", _down)
    said = str(getattr(tools, tool)({"kind": "types"}))
    assert re.search(r'chunks"?\s*: 1\b', said)


def _down(*_given: object) -> None:
    raise RuntimeError("The embedder is down.")


@pytest.mark.parametrize("tool", ["index_exists", "index_status", "about", "search"])
def test_a_source_beside_such_an_index_does_not_hide_it(
    old_tree: Path, tmp_path: Path, tool: str
) -> None:
    """The source alone answers then, so no read fails."""
    beside = indexed(tmp_path / "beside", "far")
    settings = of_the_user(Settings(sources=(f"beside={beside}",), refresh_seconds=0))
    _of_the_last_ish(old_tree)
    tools = IshTools(settings, old_tree)
    try:
        said = str(getattr(tools, tool)({"query": "first"}))
        assert "older ish" not in said
        assert ("first.py" if tool == "search" else "2") in said
        assert json.loads(tools.index_exists({}))["chunks"] == 2
    finally:
        tools.close()


def test_an_index_that_an_older_daemon_keeps_answers(
    tools: IshTools, old_tree: Path
) -> None:
    """That daemon never converts it."""
    _of_the_last_ish(old_tree)
    status = heartbeat.Status(old_tree, os.getpid(), time.time())
    heartbeat.write(heartbeat.status_for(old_tree), status)
    assert json.loads(tools.index_exists({}))["chunks"] == 1
    assert re.search(r"chunks\s*: 1\b", tools.index_status({}))
    assert "first.py" in str(tools.search({"query": "first"}))


def test_an_index_that_this_server_must_not_write_says_so(
    tools: IshTools, old_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _of_the_last_ish(old_tree)

    def build(*_given: object, **named: object) -> object:
        if named.get("reads"):
            return real(*_given, **named)  # ty: ignore
        raise StoreUnwritable("No right.")

    real = bootstrap.build_search
    monkeypatch.setattr(bootstrap, "build_search", build)
    with pytest.raises(StoreTooOld, match="older ish"):
        tools.index_status({})

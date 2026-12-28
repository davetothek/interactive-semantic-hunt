"""Test that ``ish-mcp`` answers from what is stored, and asks the daemon for more."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.vector_store.sqlite._lock import lock_file
from ish.adapters.vector_store.sqlite._schema import MIGRATES_FROM
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.ports.language_model import Passage, Reply
from ish.application.ports.vector_store import StoreTooOld
from ish.interfaces.mcp.server import UNREAD_INDEX, IshTools
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.aged import daemon_of_the_test, indexed, join_uses, old_tree, write
from tests.config_files import of_the_user
from tests.kept_paths import KeptPaths
from tests.paused_refresh import StubEmbedder
from tests.unit.interfaces.daemon import stub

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


def _refreshed(tree: Path) -> None:
    """Do the round that the daemon does after a call told it of the index."""
    with Ish(tree) as ish:
        ish.index()


@pytest.mark.parametrize(
    ("tool", "given"),
    [
        ("search", {"query": "second"}),
        ("ask", {"question": "second"}),
        ("chat", {"question": "second"}),
        ("sources", {"query": "second"}),
        ("listing", {"kind": "types"}),
    ],
)
def test_an_answer_reads_what_is_stored_and_tells_the_daemon(
    tools: IshTools, old_tree: Path, tool: str, given: dict[str, str]
) -> None:
    edit = '"chunks": 2' if tool == "listing" else "second.py"
    write(old_tree, "second")
    assert edit not in str(getattr(tools, tool)(given))
    join_uses()
    daemon = daemon_of_the_test()
    assert daemon.watched == [[old_tree]]
    assert daemon.asked == []
    _refreshed(old_tree)
    assert edit in str(getattr(tools, tool)(given))


def test_a_list_of_chunks_reads_the_files_and_counts_as_a_use(
    tools: IshTools, old_tree: Path
) -> None:
    write(old_tree, "second")
    assert "second.py" in tools.list_chunks({})
    join_uses()
    assert daemon_of_the_test().watched == [[old_tree]]


def test_a_whole_file_is_one_that_the_index_holds(
    tools: IshTools, old_tree: Path
) -> None:
    write(old_tree, "second")
    with pytest.raises(ValueError, match="The index holds no file second.py"):
        tools.read_file({"file": "second.py"})
    _refreshed(old_tree)
    assert "def second" in tools.read_file({"file": "second.py"})


CONVERTS = "The ish daemon converts it now."


@pytest.mark.parametrize("tool", ["search", "listing"])
def test_an_index_with_older_tables_answers_once_the_daemon_converted_it(
    tools: IshTools, old_tree: Path, tool: str
) -> None:
    index = bootstrap.catalog(Settings()).path_for(old_tree)
    with closing(sqlite3.connect(index)) as db, db:
        db.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
    given = {"query": "first", "kind": "types"}
    with pytest.raises(ValueError, match=CONVERTS):
        getattr(tools, tool)(given)
    assert daemon_of_the_test().asked == [[old_tree]]
    _refreshed(old_tree)
    said = str(getattr(tools, tool)(given))
    assert "older ish" not in said
    assert "first.py" in str(tools.search({"query": "first"}))
    assert json.loads(tools.about({}))["here"]["chunks"] == 1


def test_a_daemon_that_failed_to_convert_says_why(
    tools: IshTools, old_tree: Path
) -> None:
    _of_the_last_ish(old_tree)
    broken = Problem(ProblemKind.DISK, {"said": "The disk is full."})
    daemon_of_the_test().says[old_tree] = TreeState(old_tree, problem=broken)
    with pytest.raises(ValueError, match="The disk is full"):
        tools.search({"query": "first"})


def test_with_no_daemon_such_an_index_keeps_its_text(
    tools: IshTools, old_tree: Path
) -> None:
    _of_the_last_ish(old_tree)
    daemon_of_the_test().absent = NoDaemon(Absence.NEVER)
    with pytest.raises(StoreTooOld, match="older ish"):
        tools.search({"query": "first"})


def test_over_http_a_client_reads_no_name_of_such_an_index(old_tree: Path) -> None:
    """The error has the name of the tree, so only the log of the server holds it."""
    _of_the_last_ish(old_tree)
    tools = IshTools(Settings(refresh_seconds=0), old_tree, over_http=True)
    try:
        with pytest.raises(StoreTooOld):
            tools.search({"query": "first"})
        assert daemon_of_the_test().asked == [[old_tree]]
    finally:
        tools.close()


def _of_the_last_ish(tree: Path) -> None:
    """Give the index of *tree* the tables that this ish converts in place."""
    index = bootstrap.catalog(Settings()).path_for(tree)
    with closing(sqlite3.connect(index)) as db, db:
        db.execute(
            "UPDATE meta SET value = ? WHERE key = 'schema_version'", (MIGRATES_FROM,)
        )


def test_a_poll_of_such_an_index_embeds_nothing_and_asks_nobody(
    tools: IshTools, old_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client polls these, and an embedder that is down must not stop them."""
    _of_the_last_ish(old_tree)
    write(old_tree, "second")
    monkeypatch.setattr(StubEmbedder, "embed_documents", _down)
    assert json.loads(tools.index_exists({})) == {"exists": True, "chunks": 0}
    assert "older ish" in json.loads(tools.about({}))["here"]["error"]
    shown = tools.index_status({})
    assert "  refreshing: no\n  left out : An older ish wrote the index" in shown
    assert "\n  checked  : " in shown
    assert "  chunks   : 0\n" in shown
    join_uses()
    daemon = daemon_of_the_test()
    assert daemon.watched == daemon.asked == []


def _down(*_given: object) -> None:
    raise RuntimeError("The embedder is down.")


def test_a_poll_of_such_an_index_follows_the_daemon(
    tools: IshTools, old_tree: Path
) -> None:
    """An editor that asked for a refresh goes on while the reply names a step."""
    _of_the_last_ish(old_tree)
    daemon = daemon_of_the_test()
    daemon.runs()
    daemon.says[old_tree] = TreeState(old_tree, Phase.WAITING)
    shown = tools.index_status({})
    assert "refreshing: no" not in shown
    assert "  chunks   : 0\n" in shown


def test_over_http_a_poll_names_no_such_index(old_tree: Path) -> None:
    _of_the_last_ish(old_tree)
    tools = IshTools(Settings(), old_tree, over_http=True)
    try:
        shown = tools.index_status({})
        assert f"  left out : {UNREAD_INDEX}\n" in shown
        assert "older ish" not in shown
    finally:
        tools.close()


def test_with_a_server_set_a_call_with_no_source_still_reads_such_an_index(
    old_tree: Path,
) -> None:
    _of_the_last_ish(old_tree)
    settings = Settings(remote="https://docs.example.invalid/mcp")
    tools = IshTools(settings, old_tree)
    try:
        assert tools.side({}) == "here"
        search = next(tool for tool in tools.tools() if tool.name == "search_code")
        with pytest.raises(ValueError, match=CONVERTS):
            search.handler({"query": "first"})
    finally:
        tools.close()


@pytest.mark.parametrize("tool", ["index_exists", "index_status", "about", "search"])
def test_a_source_beside_such_an_index_does_not_hide_it(
    old_tree: Path, tmp_path: Path, tool: str
) -> None:
    """The source alone answers then, so no read fails, and each one names the index."""
    beside = indexed(tmp_path / "beside", "far")
    settings = of_the_user(Settings(sources=(f"beside={beside}",), refresh_seconds=0))
    _of_the_last_ish(old_tree)
    tools = IshTools(settings, old_tree)
    try:
        if tool != "index_exists":
            assert "older ish" in str(getattr(tools, tool)({"query": "first"}))
            join_uses()
            asked = daemon_of_the_test().asked
            assert asked == ([[old_tree]] if tool == "search" else [])
        _refreshed(old_tree)
        said = str(getattr(tools, tool)({"query": "first"}))
        assert "older ish" not in said
        assert ("first.py" if tool == "search" else "2") in said
        assert json.loads(tools.index_exists({}))["chunks"] == 2
    finally:
        tools.close()


class TestWhatADaemonWrote:
    """The session of the server stays open while the daemon writes."""

    @pytest.fixture(autouse=True)
    def no_model(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", stub.StubEmbedder)

    def test_a_status_counts_it(self, tmp_path: Path) -> None:
        tree = indexed(tmp_path / "tree", "first")
        tools = IshTools(Settings(), tree)
        try:
            assert "chunks   : 1\n" in tools.index_status({})
            write(tree, "second")
            assert KeptPaths(tree).refresh()
            assert "chunks   : 2\n" in tools.index_status({})
        finally:
            tools.close()

    def test_a_round_that_left_an_index_out_shows_the_change_of_another(
        self, tmp_path: Path
    ) -> None:
        """Its clients kept the old counts of each index that it did refresh."""
        held = indexed(tmp_path / "held", "first")
        changed = indexed(tmp_path / "changed", "first")
        kept = KeptPaths(tmp_path)
        tools = IshTools(Settings(), changed)
        try:
            assert kept.refresh()
            assert "languages: 1 python" in tools.index_status({})
            lock = lock_file(bootstrap.catalog(Settings()).path_for(held))
            lock.unlink()
            # A directory opens for no writer, also for root.
            lock.mkdir()
            # The count of chunks stays, so only the mark of the index changes.
            (changed / "first.py").unlink()
            (changed / "first.md").write_text("# First\n\nText.\n")
            assert not kept.refresh()
            wrong = {state.tree: state.problem is not None for state in kept.states()}
            assert wrong == {held: True, changed: False}
            assert "languages: 1 markdown\n" in tools.index_status({})
        finally:
            tools.close()

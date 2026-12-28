"""Test that a command reads what is stored, and then has the daemon refresh it.

The daemon of each test is a ``LocalDaemon``. ``test_index_by_daemon.py`` has the
searches over a real one.
"""

import os
import sqlite3
import sys
import threading
from contextlib import closing
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.daemon.mcp import HANDSHAKE_SECONDS
from ish.adapters.vector_store.sqlite import SqliteVectorStore
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Phase,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.application.ports.language_model import Passage, Quote, Reply
from ish.interfaces.cli import main as cli
from ish.interfaces.cli import run
from ish.interfaces.python.api import Ish
from ish.settings import Settings, user_config_path
from tests.aged import (
    CASES,
    Case,
    age,
    arrange,
    daemon_of_the_test,
    each_text,
    indexed,
    old_tree,
    write,
)
from tests.config_files import of_the_user
from tests.integration.cli.test_cli_ask import FakeModel

__all__ = ["old_tree"]

READS = [["first"], ["ask", "first"], ["list", "types"]]
each_read = pytest.mark.parametrize("line", READS, ids=["search", "ask", "list"])


class Model(FakeModel):
    """Answer each question from its first source."""

    def answer(self, question, sources, on_block=None, conversation=""):
        first = sources[0].id
        said = Passage("It gives 1", (first,), (Quote(first, "return 1"),))
        return Reply(passages=(said, Passage(".")), covered=True)


@pytest.fixture(autouse=True)
def model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        bootstrap, "build_language_model", lambda settings, **_named: Model()
    )


@pytest.fixture()
def tree(old_tree: Path, capsys) -> Path:
    capsys.readouterr()
    return old_tree


class TestTheTexts:
    @each_text
    def test_a_search_shows_each_one_after_its_results(
        self, tree: Path, case: Case, capsys
    ) -> None:
        said = arrange(case, tree)
        assert run(["first", str(tree)]) == 0
        shown = capsys.readouterr()
        assert "first" in shown.out
        assert said in shown.err

    @each_read
    def test_a_current_index_says_nothing(self, tree: Path, capsys, line) -> None:
        assert run([*line, str(tree)]) == 0
        shown = capsys.readouterr()
        assert shown.out
        assert "The index of" not in shown.err

    @each_read
    def test_each_command_says_how_old_the_index_is(
        self, tree: Path, capsys, line
    ) -> None:
        said = arrange(CASES["T2"], tree)
        assert run([*line, str(tree)]) == 0
        assert said in capsys.readouterr().err

    def test_a_daemon_that_is_slow_leaves_the_age(
        self, tree: Path, capsys, monkeypatch
    ) -> None:
        """The program waits a short time, and does not know what the daemon does."""
        age(tree)
        monkeypatch.setattr(Ish, "use", _told_with_no_answer)
        assert run(["first", str(tree)]) == 0
        said = capsys.readouterr().err
        assert said.endswith(f"The index of {tree} was checked 3 h ago.\n")

    @each_read
    def test_each_wait_for_the_daemon_has_an_end(
        self, tree: Path, capsys, monkeypatch, line
    ) -> None:
        """It is longer than the client gives a daemon that hangs, so ish names it."""
        waits, ended, real = [], threading.Event(), Ish.use

        def use(ish: Ish, seconds: float | None = None, *, now: bool = False) -> None:
            waits.append(seconds)
            real(ish, 0, now=now)

        def watch(_trees) -> list[TreeState]:
            assert ended.wait(10)
            return []

        monkeypatch.setattr(Ish, "use", use)
        monkeypatch.setattr(daemon_of_the_test(), "watch", watch)
        assert run([*line, str(tree)]) == 0
        ended.set()
        assert waits
        assert all(HANDSHAKE_SECONDS < seconds < 3 for seconds in waits)
        assert capsys.readouterr().out

    @each_read
    def test_an_old_source_beside_the_tree_is_named(
        self, tree: Path, capsys, line
    ) -> None:
        source = indexed(tree.parent / "source", "one")
        of_the_user(Settings(sources=(f"beside={source}",)))
        age(source)
        assert run([*line, str(tree)]) == 0
        said = f"The index of {source} was checked 3 h ago. The ish daemon checks it"
        assert said in capsys.readouterr().err

    @each_read
    def test_a_wrong_word_in_the_option_daemon_stops_no_answer(
        self, tree: Path, capsys, monkeypatch, build_starter, line
    ) -> None:
        age(tree)
        monkeypatch.setattr(bootstrap, "build_starter", build_starter)
        monkeypatch.setenv("ISH_DAEMON", "false")
        assert run([*line, str(tree)]) == 0
        shown = capsys.readouterr()
        assert shown.out
        assert "Option 'daemon' has an invalid value 'false'" in shown.err

    def test_a_search_with_no_daemon_refreshes_nothing(self, tree: Path) -> None:
        age(tree)
        write(tree, "second")
        daemon_of_the_test().absent = NoDaemon(Absence.NEVER)
        assert run(["second", str(tree)]) == 0
        with Ish(tree) as ish:
            assert ish.held() == 1


def _told_with_no_answer(ish: Ish, seconds: float | None = None) -> None:
    assert seconds == cli.DAEMON_SECONDS
    ish._told = 0.0


class TestWhatTheDaemonIsAsked:
    @each_read
    def test_a_folder_asks_for_the_whole_tree(self, tree: Path, line) -> None:
        write(tree / "sub", "deep")
        with Ish(tree) as ish:
            assert ish.index() == 2
        daemon_of_the_test().asked.clear()
        assert run([*line, str(tree / "sub")]) == 0
        daemon = daemon_of_the_test()
        assert daemon.watched == [[tree]]
        assert daemon.asked == []

    def test_a_parent_asks_for_each_index_below_it(self, tree: Path) -> None:
        other = indexed(tree.parent / "other", "one")
        assert run(["first", str(tree.parent)]) == 0
        (asked,) = daemon_of_the_test().watched
        assert sorted(asked) == sorted([tree, other])

    @each_read
    def test_an_index_in_memory_asks_no_daemon(self, tree: Path, line, capsys) -> None:
        write(tree, "second")
        assert run([*line, str(tree), "--no-cache"]) == 0
        daemon = daemon_of_the_test()
        assert daemon.watched == daemon.asked == []
        assert "checked" not in capsys.readouterr().err

    def test_an_edit_shows_in_the_first_search_with_refresh(
        self, tree: Path, capsys
    ) -> None:
        write(tree, "second")
        assert run(["second", str(tree)]) == 0
        assert "second.py" not in capsys.readouterr().out
        assert run(["--refresh", "second", str(tree)]) == 0
        shown = capsys.readouterr()
        assert "second.py" in shown.out
        # The refresh was the use. The search after it asks for nothing more.
        assert daemon_of_the_test().watched == [[tree]]


class TestTheOrder:
    @each_read
    def test_the_results_are_out_before_the_daemon_is_looked_for(
        self, tree: Path, monkeypatch, line
    ) -> None:
        """A pipe holds back what a program wrote, until it flushes."""
        read, write_end = os.pipe()
        seen: list[bytes] = []
        real = bootstrap.build_daemon

        def build(*given, **named):
            if not seen:
                seen.append(os.read(read, 1 << 16))
            return real(*given, **named)

        monkeypatch.setattr(bootstrap, "build_daemon", build)
        with open(write_end, "w") as out:
            os.set_blocking(read, False)
            monkeypatch.setattr(sys, "stdout", out)
            assert run([*line, str(tree)]) == 0
        os.close(read)
        assert seen and seen[0].strip()

    @each_read
    def test_a_read_opens_nothing_to_write_and_looks_at_no_file(
        self, tree: Path, monkeypatch, line, capsys
    ) -> None:
        """An audit hook would stay for good, so watch the calls of the walk."""
        looked: list[str] = []
        kept = os.scandir

        def scandir(path=".") -> object:
            if Path(os.fsdecode(path)).is_relative_to(tree):
                looked.append(str(path))
            return kept(path)

        def writes(*_given, **_named) -> None:
            pytest.fail("A read opened an index to write.")

        monkeypatch.setattr(os, "scandir", scandir)
        monkeypatch.setattr(SqliteVectorStore, "__init__", writes)
        write(tree, "second")
        assert run([*line, str(tree)]) == 0
        assert looked == []
        assert capsys.readouterr().out


class TestATreeWithNoIndex:
    @each_read
    def test_it_ends_with_1_and_asks_nobody(self, tmp_path: Path, line, capsys) -> None:
        write(tmp_path / "new", "one")
        assert run([*line, str(tmp_path / "new")]) == 1
        assert "has no index yet. Run ish index" in capsys.readouterr().err
        daemon = daemon_of_the_test()
        assert daemon.watched == daemon.asked == []

    @each_read
    def test_with_a_source_beside_it_ends_with_3(
        self, tree: Path, tmp_path: Path, line, capsys
    ) -> None:
        new = tmp_path / "new"
        write(new, "one")
        path = user_config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"[[sources]]\nname = 'beside'\npath = '{tree.as_posix()}'\n")
        assert run([*line, str(new)]) == 3
        shown = capsys.readouterr()
        assert shown.out
        assert "has no index yet" in shown.err
        # The source is an index that somebody reads.
        assert daemon_of_the_test().watched == [[tree]]


class TestAnIndexWithOlderTables:
    @pytest.fixture()
    def older(self, tree: Path) -> Path:
        index = bootstrap.catalog(Settings()).path_for(tree)
        with closing(sqlite3.connect(index)) as db, db:
            db.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
        return tree

    def test_the_daemon_converts_it(self, older: Path, capsys) -> None:
        assert run(["first", str(older)]) == 1
        said = f"An older ish wrote the index of {older}. The ish daemon converts it"
        assert said in capsys.readouterr().err
        daemon = daemon_of_the_test()
        assert (daemon.watched, daemon.asked) == ([[older]], [[older]])

    def test_a_refresh_that_failed_gives_its_reason(self, older: Path, capsys) -> None:
        problem = Problem(ProblemKind.DISK, {"said": "The disk is full."})
        daemon_of_the_test().says[older] = TreeState(older, Phase.IDLE, problem=problem)
        assert run(["first", str(older)]) == 1
        assert "The disk is full." in capsys.readouterr().err
        assert daemon_of_the_test().asked == []

    def test_with_no_daemon_it_names_the_command(self, older: Path, capsys) -> None:
        daemon_of_the_test().absent = NoDaemon(Absence.NEVER)
        assert run(["first", str(older)]) == 1
        said = capsys.readouterr().err
        assert "Refresh it before you read it, for example with --refresh." in said

    def test_a_refresh_that_failed_asks_for_no_second_one(
        self, older: Path, capsys
    ) -> None:
        problem = Problem(ProblemKind.DISK, {"said": "The disk is full."})
        daemon_of_the_test().says[older] = TreeState(older, Phase.IDLE, problem=problem)
        assert run(["--refresh", "first", str(older)]) == 1
        said = capsys.readouterr().err
        assert "The disk is full." in said
        assert f"An older ish wrote the index of {older}." in said
        assert "converts it now" not in said
        daemon = daemon_of_the_test()
        assert (daemon.watched, daemon.asked) == ([], [[older]])

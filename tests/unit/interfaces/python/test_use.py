"""Test how a session tells the daemon of a read, and what it hears."""

import sqlite3
import threading
import time
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters import file_source
from ish.application.freshness import State
from ish.application.ports.daemon import (
    Absence,
    NoDaemon,
    Problem,
    ProblemKind,
    TreeState,
)
from ish.interfaces.python import api
from ish.interfaces.python.api import Ish
from ish.settings import ConfigError, Settings, load_settings
from tests.aged import age, daemon_of_the_test, indexed, join_uses, old_tree, write
from tests.config_files import of_the_user
from tests.unit.application.fake_source import FakeSource

__all__ = ["old_tree"]

LONG = 10


class TestAUse:
    def test_a_question_tells_the_daemon_once_a_minute(
        self, old_tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        now = [1000.0]
        monkeypatch.setattr(api.time, "monotonic", lambda: now[0])
        daemon = daemon_of_the_test()
        with Ish(old_tree) as ish:
            for seconds, uses in ((0, 1), (59, 1), (1, 2)):
                now[0] += seconds
                ish.search("first")
                ish.chunks()
                ish.listing("types")
                join_uses()
                assert daemon.watched == [[old_tree]] * uses

    def test_a_session_that_tells_nothing_says_nothing(self, old_tree: Path) -> None:
        age(old_tree)
        with Ish(old_tree, tells=False) as ish:
            ish.search("first")
            assert ish.freshness() is None
            assert ish.reach().aged is None
            assert daemon_of_the_test().watched == []
            ish.use()
            assert "checks it now" in (ish.reach().aged or "")

    def test_a_silent_daemon_holds_back_no_answer(
        self, old_tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The call goes on beside the session, and its answer counts later."""
        age(old_tree)
        daemon, answers = daemon_of_the_test(), threading.Event()
        real = daemon.watch

        def watch(trees: Sequence[Path]) -> list[TreeState]:
            assert answers.wait(LONG)
            return real(trees)

        monkeypatch.setattr(daemon, "watch", watch)
        with Ish(old_tree) as ish:
            ish.use(0)
            assert [chunk.symbol for chunk, _ in ish.search("first")] == ["first"]
            assert ish.in_the_daemon == {}
            said = f"The index of {old_tree} was checked 3 h ago."
            assert ish.reach().aged == said
            answers.set()
            join_uses()
            assert ish.in_the_daemon == {old_tree: TreeState(old_tree)}
            assert ish.reach().aged == f"{said} The ish daemon checks it now."

    def test_an_index_in_memory_and_a_tree_with_none_ask_nobody(
        self, old_tree: Path, tmp_path: Path
    ) -> None:
        write(tmp_path / "new", "one")
        with (
            Ish(tmp_path / "new") as new,
            Ish(old_tree, settings=Settings(no_cache=True)) as ish,
        ):
            for session in (new, ish):
                session.use()
                session.refresh()
                assert session.freshness() is None
            assert ish.held() == 1
        daemon = daemon_of_the_test()
        assert daemon.watched == daemon.asked == []

    def test_a_closed_connection_is_no_news(self, old_tree: Path) -> None:
        age(old_tree)
        with Ish(old_tree) as ish:
            daemon_of_the_test().absent = NoDaemon(Absence.CLOSED)
            ish.use()
            assert ish.reach().aged == f"The index of {old_tree} was checked 3 h ago."

    def test_hang_up_ends_a_call_that_waits(
        self, old_tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        daemon, closed = daemon_of_the_test(), threading.Event()

        def index(*_given: object, **_named: object) -> list[TreeState]:
            ish.hang_up()
            assert closed.wait(LONG)
            raise NoDaemon(Absence.CLOSED)

        monkeypatch.setattr(daemon, "index", index)
        monkeypatch.setattr(daemon, "close", closed.set)
        with Ish(old_tree) as ish:
            assert ish.refresh() == 1


class TestTheEndOfASession:
    """The thread that tells the daemon ends with the program."""

    @pytest.fixture()
    def order(self, old_tree: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """Return what happened. The daemon answers once ``close()`` waits for it."""
        daemon, waits, order = daemon_of_the_test(), threading.Event(), []
        join = threading.Thread.join

        def joined(thread: threading.Thread, timeout: float | None = None) -> None:
            if thread.name == "ish-use":
                assert timeout == api.TELL_SECONDS
                waits.set()
            join(thread, timeout)

        def watch(trees: Sequence[Path]) -> list[TreeState]:
            assert waits.wait(LONG)
            order.append("told")
            return []

        def close() -> None:
            order.append("hung up")
            waits.set()

        monkeypatch.setattr(threading.Thread, "join", joined)
        monkeypatch.setattr(daemon, "watch", watch)
        monkeypatch.setattr(daemon, "close", close)
        return order

    def test_a_script_that_ends_at_once_tells_the_daemon(
        self, old_tree: Path, order: list[str]
    ) -> None:
        with Ish(old_tree) as ish:
            ish.search("first")
        assert order[:2] == ["told", "hung up"]

    def test_a_program_with_a_refresh_on_a_thread_ends_at_once(
        self, old_tree: Path, order: list[str]
    ) -> None:
        with Ish(old_tree) as ish:
            with ish.refresh_pending():
                ish.search("first")
        assert order[0] == "hung up"

    def test_a_daemon_that_hangs_is_left(
        self, old_tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        daemon, closed = daemon_of_the_test(), threading.Event()

        def watch(_trees: Sequence[Path]) -> list[TreeState]:
            assert closed.wait(LONG)
            raise NoDaemon(Absence.CLOSED)

        monkeypatch.setattr(api, "TELL_SECONDS", 0.0)
        monkeypatch.setattr(daemon, "watch", watch)
        monkeypatch.setattr(daemon, "close", closed.set)
        with Ish(old_tree) as ish:
            ish.search("first")
        assert closed.is_set()


class TestAWrongWordInTheOptionDaemon:
    @pytest.fixture()
    def ish(self, old_tree: Path, build_starter, monkeypatch):
        monkeypatch.setattr(bootstrap, "build_starter", build_starter)
        with Ish(old_tree, settings=Settings(daemon="false")) as ish:
            yield ish

    def test_the_index_answers_and_the_reach_names_it(self, ish: Ish) -> None:
        assert len(ish.search("first")) == 1
        assert ish.reach().aged is None
        assert ish.refresh() == 1
        said = "No ish daemon can start, because Option 'daemon' has an invalid value"
        assert said in (ish.reach().aged or "")

    def test_a_build_of_the_index_still_stops(self, ish: Ish) -> None:
        with pytest.raises(ConfigError, match="invalid value 'false'"):
            ish.index()


class TestASourceBesideTheTree:
    @pytest.fixture()
    def source(self, old_tree: Path) -> Path:
        source = indexed(old_tree.parent / "source", "one")
        of_the_user(Settings(sources=(f"beside={source}",)))
        return source

    def test_an_old_one_is_named(self, old_tree: Path, source: Path) -> None:
        with Ish(old_tree) as ish:
            assert ish.reach().aged is None
            age(source)
            assert ish.reach().aged == f"The index of {source} was checked 3 h ago."
            assert list(ish.checks()) == [old_tree]

    def test_one_that_failed_is_named(self, old_tree: Path, source: Path) -> None:
        problem = Problem(ProblemKind.OTHER, {"said": "It went wrong."})
        daemon_of_the_test().says[source] = TreeState(source, problem=problem)
        with Ish(old_tree) as ish:
            ish.use()
            assert (ish.reach().aged or "").startswith(
                f"The last refresh of {source} failed: It went wrong."
            )

    @pytest.mark.parametrize("kind", [ProblemKind.LEFT, ProblemKind.SOURCE])
    def test_one_that_stays_as_it_is_does_not_hide_an_old_tree(
        self, old_tree: Path, source: Path, kind: ProblemKind
    ) -> None:
        problem = Problem(kind, {"said": "It went wrong."})
        daemon_of_the_test().says[source] = TreeState(source, problem=problem)
        age(old_tree)
        with Ish(old_tree) as ish:
            ish.use()
            said = f"The index of {old_tree} was checked 3 h ago."
            assert ish.reach().notice == f"{said} The ish daemon checks it now."

    def test_an_old_one_is_named_for_a_tree_with_no_index(
        self, old_tree: Path, source: Path
    ) -> None:
        age(source)
        write(old_tree.parent / "bare", "two")
        with Ish(old_tree.parent / "bare") as ish:
            reach = ish.reach()
            assert reach.partial
            said = f"The index of {source} was checked 3 h ago."
            assert reach.notice == f"{reach.missing} {said}"


class TestAnIndexOfAnOlderIsh:
    """Another index answers in its place, so the read does not fail."""

    @pytest.fixture()
    def older(self, old_tree: Path) -> Path:
        older = indexed(old_tree.parent / "older", "one")
        index = bootstrap.catalog(Settings()).path_for(older)
        with closing(sqlite3.connect(index)) as db, db:
            db.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
        return older

    def test_the_daemon_converts_it_with_no_check_due(
        self, old_tree: Path, older: Path
    ) -> None:
        daemon = daemon_of_the_test()
        with Ish(old_tree.parent) as ish:
            assert "older ish" in (ish.unread() or "")
            ish.search("first")
            join_uses()
            assert set(daemon.watched[0]) == {old_tree, older}
            assert daemon.asked == [[older]]
            assert set(ish.in_the_daemon) == {old_tree, older}

    def test_one_that_failed_keeps_its_wait(self, old_tree: Path, older: Path) -> None:
        problem = Problem(ProblemKind.OTHER, {"said": "It went wrong."})
        daemon_of_the_test().says[older] = TreeState(older, problem=problem)
        with Ish(old_tree.parent) as ish:
            ish.search("first")
            join_uses()
        assert daemon_of_the_test().asked == []


class TestARefresh:
    def test_one_that_no_daemon_does_is_named_after_a_fresh_check(
        self, old_tree: Path
    ) -> None:
        """The caller asked because of an edit, which the last check did not see."""
        daemon_of_the_test().absent = NoDaemon(Absence.NEVER)
        with Ish(old_tree) as ish:
            ish.use()
            assert ish.freshness() == api.Freshness(State.CURRENT)
            for ask in (ish.refresh, ish.use):
                ask()
                fresh = ish.freshness()
                assert fresh is not None
                assert fresh.state is State.BEHIND
                assert "No ish daemon runs" in (fresh.text or "")
            # Another program checked the tree since.
            age(old_tree, hours=-1)
            assert ish.freshness() == api.Freshness(State.CURRENT)

    @pytest.mark.parametrize("problem", [False, True])
    def test_an_index_run_after_it_makes_the_index_current(
        self, old_tree: Path, monkeypatch: pytest.MonkeyPatch, problem: bool
    ) -> None:
        """A check counts whole seconds, so the run can end in the same second."""
        now = [int(time.time()) + 1.5]
        monkeypatch.setattr(time, "time", lambda: now[0])
        daemon = daemon_of_the_test()
        failed = Problem(ProblemKind.OTHER, {"said": "It went wrong."})
        with Ish(old_tree) as ish:
            if problem:
                daemon.says[old_tree] = TreeState(old_tree, problem=failed)
            else:
                daemon.absent = NoDaemon(Absence.NEVER)
            ish.refresh()
            assert ish.reach().aged is not None
            daemon.says.clear()
            now[0] += 0.2
            ish.index(here=not problem)
            assert ish.reach().aged is None

    def test_it_brings_the_index_up_to_date(self, old_tree: Path) -> None:
        age(old_tree)
        write(old_tree, "second")
        with Ish(old_tree) as ish:
            assert ish.held() == 1
            assert ish.refresh() == 2
            assert ish.freshness() == api.Freshness(State.CURRENT)
        assert daemon_of_the_test().asked == [[old_tree]]

    def test_an_index_that_another_program_writes_waits(self, old_tree: Path) -> None:
        said = Problem(ProblemKind.LOCK, {"said": "Another ish writes it."})
        daemon = daemon_of_the_test()
        with Ish(old_tree) as ish:
            assert not ish.refresh_waits
            daemon.says[old_tree] = TreeState(old_tree, problem=said)
            ish.refresh()
            assert ish.refresh_waits
            assert (ish.reach().aged or "").startswith("Another ish writes it.")
            daemon.says.clear()
            ish.refresh()
            assert not ish.refresh_waits

    def test_a_tree_on_a_server_that_was_just_checked_gets_a_use_alone(
        self, old_tree: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A round of it costs its server a listing."""
        source = FakeSource({"a.py": b"def a():\n    pass\n"})
        monkeypatch.setitem(file_source.FILE_SOURCES, "svn", lambda url, rev: source)
        of_the_user(Settings(sources=("specs=svn://svn.example.invalid/hw",)))
        (root,) = bootstrap.source_roots(load_settings(projects=False))
        daemon = daemon_of_the_test()
        with Ish(old_tree) as ish:
            ish.index()
            daemon.asked.clear()
            ish.refresh()
            assert (daemon.watched, daemon.asked) == ([[root]], [[old_tree]])
            age(root)
            ish.refresh()
            assert daemon.asked == [[old_tree], [old_tree, root]]


def test_a_parent_uses_each_index_below_it(old_tree: Path) -> None:
    other = indexed(old_tree.parent / "other", "one")
    with Ish(old_tree.parent) as ish:
        ish.use()
        assert set(ish.in_the_daemon) == {old_tree, other}


def test_the_settings_reach_the_daemon(old_tree: Path) -> None:
    with Ish(old_tree, settings=Settings(refresh_seconds=7.0)) as ish:
        ish.use()
    settings = daemon_of_the_test().settings
    assert settings is not None
    assert settings.refresh_seconds == 7.0
    assert bootstrap.build_daemon() is daemon_of_the_test()

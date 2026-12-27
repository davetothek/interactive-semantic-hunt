"""Test the status files that the daemon writes, and the nudges that it reads."""

import os
import threading
import time
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.ports.daemon import Phase, TreeState
from ish.application.ports.indexer import Owner, Plan, StepCallback
from ish.application.progress import EMBED, HELD, READ, Progress
from ish.interfaces import heartbeat
from ish.interfaces.daemon import _files
from ish.interfaces.gui.trees import signature
from ish.interfaces.mcp.server import IshTools
from ish.interfaces.python.api import Ish
from ish.settings import Settings
from tests.kept_paths import KeptPaths
from tests.unit.application.test_keeping import FakeIndexer
from tests.unit.interfaces.daemon.stub import StubEmbedder

# A plan holds resolved paths, which have a drive on Windows.
ONE, SUB, TWO = (Path(name).resolve() for name in ("/p/one", "/p/one/sub", "/p/two"))


class Planned(KeptPaths):
    """The daemon over plans that the test sets, with a fake for each refresh."""

    def __init__(self, *plans: Plan) -> None:
        self.fake = FakeIndexer()
        self.fake.plans = {plan.tree: plan for plan in plans}
        super().__init__(*(plan.tree for plan in plans), indexer=self.fake)
        # One clock for all, so a test can name the time of each round.
        self.keeping._wall = self.files._wall = lambda: self.now

    def later(self, seconds: float) -> None:
        """Move the clocks, and do what is due then."""
        self.now += seconds
        while self.keeping.turn():
            self.write()
        self.write()

    def during(self, tree: Path, *steps: Progress) -> heartbeat.Status:
        """Refresh, and return the status after the last of *steps* of *tree*."""
        seen: list[heartbeat.Status] = []

        def refresh(on_step: StepCallback) -> None:
            for step in steps:
                on_step(step)
            self.write()
            seen.append(self.status(self.paths[0]))

        self.fake.refreshes[tree] = refresh
        self.refresh()
        return seen[-1]


def planned(tree: Path, *trees: Path, **more) -> Plan:
    return Plan(tree, tuple(Owner(owner) for owner in trees or (tree,)), **more)


class TestAStatus:
    def test_a_plan_claims_the_path_before_its_first_round(self) -> None:
        kept = Planned(
            planned(ONE, identity=(ONE / ".git", ONE), interval=7.0, left={SUB: "why"})
        )
        kept.plan()
        status = kept.status()
        assert (status.tree, status.pid) == (ONE, os.getpid())
        assert (status.repository, status.checkout) == (ONE / ".git", ONE)
        assert (status.refresh_seconds, status.left) == (7.0, {SUB: "why"})
        assert status.index == bootstrap.index_dir(Settings()).resolve()
        assert status.refreshing == _files.WAITING
        assert (status.last_finished, status.last_round) == (None, None)

    def test_a_path_has_no_file_before_its_plan(self) -> None:
        kept = Planned(planned(ONE))
        kept.write()
        assert heartbeat.statuses() == []

    def test_it_says_what_the_refresh_does_as_text_and_as_numbers(self) -> None:
        kept = Planned(planned(ONE, ONE, SUB))
        status = kept.during(SUB, Progress(READ, 3, 9))
        assert status.refreshing == "Refreshing 2 of 2: sub, Reading 3 of 9 files"
        assert (status.stage, status.done, status.total) == (READ, 3, 9)
        assert status.step_tree == SUB
        after = kept.status()
        assert after.refreshing is None
        assert (after.stage, after.done, after.total) == (None, 0, 0)

    def test_it_stays_with_one_of_two_rounds_until_that_round_ends(self) -> None:
        """A bar jumped between two indexes, and the pace belonged to neither."""
        kept = Planned(planned(ONE, ONE, SUB))
        kept.plan()

        def said(**done: int) -> tuple[Path | None, int]:
            for tree, count in ((ONE, done.get("one")), (SUB, done.get("sub"))):
                state = TreeState(tree)
                if count is not None:
                    state = TreeState(tree, Phase.REFRESHING, READ, count, 9)
                kept.board.post(state)
            kept.write()
            status = kept.status()
            return status.step_tree, status.done

        assert said(sub=3) == (SUB, 3)
        assert said(one=1, sub=4) == (SUB, 4)
        assert said(one=2) == (ONE, 2)
        assert said() == (None, 0)

    def test_it_counts_the_chunks_that_need_no_vector(self) -> None:
        kept = Planned(planned(ONE))
        status = kept.during(ONE, Progress(EMBED, 0, 9, reused=4))
        assert status.refreshing is not None and "(4 reused)" in status.refreshing

    def test_it_gives_the_oldest_check_and_the_newest_round(self) -> None:
        """An index with a long interval read as current for hours."""
        owners = (Owner(ONE, None, 10.0), Owner(SUB, None, 0.0))
        kept = Planned(Plan(ONE, owners, interval=100.0))
        kept.refresh()
        first = kept.now
        kept.later(10)
        status = kept.status()
        assert (status.last_finished, status.last_round) == (first, first + 10)
        assert not status.incomplete

    def test_a_round_that_leaves_an_index_out_is_no_check_of_it(self) -> None:
        kept = Planned(planned(ONE, ONE, SUB))
        assert kept.refresh()
        first = kept.now
        kept.fake.refreshes[SUB] = lambda on_step: on_step(Progress(HELD))
        kept.now += 10
        assert not kept.refresh()
        after = kept.status()
        assert (after.last_finished, after.last_round) == (first, first + 10)
        assert after.incomplete
        # A later look at the same states is the end of no round.
        kept.now += heartbeat.BEAT_SECONDS
        kept.write()
        assert kept.status().last_round == first + 10

    def test_the_check_on_record_counts_before_the_first_round(self) -> None:
        kept = Planned(
            Plan(ONE, (Owner(ONE, None, 0.0, checked=5.0), Owner(SUB, checked=7.0)))
        )
        kept.plan()
        status = kept.status()
        assert (status.last_finished, status.last_round) == (5.0, None)

    def test_a_round_ends_on_it_while_another_index_is_due(self) -> None:
        """With rounds longer than the interval, no client saw a change."""
        kept = Planned(planned(ONE, ONE, SUB))
        seen: list[heartbeat.Status] = []

        def refresh(_on_step: StepCallback) -> None:
            kept.write()
            seen.append(kept.status())

        kept.fake.refreshes[SUB] = refresh
        kept.refresh()
        assert seen[0].last_round == kept.now
        assert seen[0].last_finished is None

    def test_a_round_that_ended_before_the_first_look_counts(self) -> None:
        kept = Planned(planned(ONE))
        while kept.keeping.turn():
            pass
        kept.write()
        assert kept.status().last_round == kept.now

    def test_a_path_that_is_gone_loses_its_file(self) -> None:
        """Each client refreshes itself again, and a dead path keeps nobody."""
        kept = Planned(planned(ONE), planned(TWO))
        kept.refresh()
        kept.fake.plans[ONE] = None
        kept.refresh()
        assert [status.tree for status in heartbeat.statuses()] == [TWO]

    def test_the_end_takes_each_file_away(self) -> None:
        kept = Planned(planned(ONE), planned(TWO))
        kept.refresh()
        kept.close()
        assert heartbeat.statuses() == []

    def test_one_that_cannot_be_written_is_reported(self, monkeypatch, caplog) -> None:
        def refused(path, status):
            raise OSError("read-only")

        monkeypatch.setattr(heartbeat, "write", refused)
        Planned(planned(ONE)).refresh()
        assert "Cannot write the status" in caplog.text


class TestWhenAFileIsWritten:
    @pytest.fixture()
    def written(self, monkeypatch) -> list[heartbeat.Status]:
        seen: list[heartbeat.Status] = []
        monkeypatch.setattr(
            heartbeat, "write", lambda path, status: seen.append(status)
        )
        return seen

    def test_with_no_change_only_on_the_beat(self, written) -> None:
        """A long batch reports nothing, and the daemon must not read as dead."""
        kept = Planned(planned(ONE))
        kept.refresh()
        written.clear()
        kept.now += heartbeat.BEAT_SECONDS - 1
        kept.write()
        assert written == []
        kept.now += 1
        kept.write()
        assert len(written) == 1

    def test_a_step_at_most_each_half_second(self, written) -> None:
        """Embedding reports every batch, and the file is not written for each."""
        kept = Planned(planned(ONE))

        def refresh(on_step: StepCallback) -> None:
            for done in range(0, 80, 8):
                on_step(Progress(EMBED, done, 80))
                kept.write()

        kept.fake.refreshes[ONE] = refresh
        kept.refresh()
        assert [status.done for status in written if status.stage == EMBED] == [0]


class TestANudge:
    def test_it_starts_a_round_of_each_index_of_the_path(self) -> None:
        kept = Planned(planned(ONE, ONE, SUB))
        kept.refresh()
        kept.fake.jobs.clear()
        kept.write()
        assert kept.keeping.turn() is False
        heartbeat.nudge(ONE)
        kept.write()
        assert not heartbeat.nudge_for(ONE).exists()
        while kept.keeping.turn():
            pass
        assert kept.fake.visited == [ONE, SUB]

    def test_the_thread_takes_it_and_ends_with_the_daemon(self) -> None:
        kept = Planned(planned(ONE))
        kept.refresh()
        asked = threading.Event()
        kept.keeping.ask = lambda path: asked.set()  # type: ignore[method-assign]
        heartbeat.nudge(ONE)
        kept.files.start()
        # A state of the board wakes the thread, so the test waits for no look.
        kept.board.post(TreeState(ONE, Phase.REFRESHING))
        assert asked.wait(30)
        kept.files.close()
        assert not kept.files._thread.is_alive()
        assert not heartbeat.status_for(ONE).exists()


class TestAnotherDaemon:
    @pytest.fixture(autouse=True)
    def alive(self, monkeypatch) -> None:
        monkeypatch.setattr(heartbeat, "alive", lambda pid: pid != 1)

    def running(self, **changes) -> heartbeat.Status:
        said = {"tree": ONE, "pid": os.getpid() + 1, "updated": time.time()} | changes
        status = heartbeat.Status(**said)
        heartbeat.write(heartbeat.status_for(ONE), status)
        return status

    @pytest.mark.parametrize("index", [None, "same"])
    def test_one_that_keeps_the_same_indexes_is_found(
        self, tmp_path: Path, index: str | None
    ) -> None:
        said = self.running(index=None if index is None else tmp_path)
        assert _files.running_beside(tmp_path, lambda pid: False) == said
        assert _files.running_beside(tmp_path, lambda pid: pid == said.pid) is None

    @pytest.mark.parametrize(
        "changes",
        [
            {"updated": 0.0},
            {"pid": 1},
            {"pid": os.getpid()},
            {"index": Path("/elsewhere")},
        ],
    )
    def test_one_that_is_dead_or_elsewhere_is_not(
        self, tmp_path: Path, changes: dict
    ) -> None:
        self.running(**changes)
        assert _files.running_beside(tmp_path, lambda pid: False) is None


class TestTheClients:
    """Each client reads the status as it reads the one of a real daemon."""

    @pytest.fixture(autouse=True)
    def alive(self, monkeypatch) -> None:
        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubEmbedder)
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)

    @pytest.fixture()
    def worktree(self, tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
        """Two checkouts of one repository, side by side, each with an index."""
        main, beside = tmp_path / "main", tmp_path / "beside"
        monkeypatch.setattr(
            bootstrap, "repository_identity", lambda root: (main / ".git", root)
        )
        for tree in (main, beside):
            tree.mkdir()
            (tree / "a.py").write_text("def first():\n    pass\n")
            with Ish(tree) as ish:
                ish.index()
        return main, beside

    def test_an_ish_mcp_of_a_worktree_leaves_it_to_a_daemon_that_reaches_it(
        self, worktree: tuple[Path, Path], monkeypatch
    ) -> None:
        main, beside = worktree
        kept = KeptPaths(main)
        kept.refresh()
        (beside / "b.py").write_text("def second():\n    pass\n")
        kept.refresh()
        tools = IshTools(Settings(), beside)
        try:
            assert f"kept by  : ish-daemon {os.getpid()} for {main}" in (
                tools.index_status({})
            )
            with Ish(beside) as ish:
                assert ish.kept_by() is not None
                assert ish.held() == 2
        finally:
            tools.close()

    def test_it_refreshes_the_worktree_itself_when_the_status_names_no_repository(
        self, worktree: tuple[Path, Path]
    ) -> None:
        """Such a daemon reaches no other checkout, so nobody else would."""
        main, beside = worktree
        kept = Planned(planned(main))
        kept.refresh()
        assert kept.status().repository is None
        (beside / "b.py").write_text("def second():\n    pass\n")
        with Ish(beside) as ish:
            assert ish.kept_by() is None
            assert ish.refresh() == 2

    def test_a_round_that_left_an_index_out_shows_the_change_of_another(
        self, tmp_path: Path
    ) -> None:
        """Its clients kept the old counts of each index that it did refresh."""
        held, changed = tmp_path / "held", tmp_path / "changed"
        for tree in (held, changed):
            tree.mkdir()
            (tree / "a.py").write_text("def first():\n    pass\n")
            with Ish(tree) as ish:
                ish.index()
        kept = KeptPaths(tmp_path)
        tools = IshTools(Settings(), changed)
        try:
            assert kept.refresh()
            before = kept.status()
            assert "languages: 1 python" in tools.index_status({})
            lock = _lock_of(held)
            lock.unlink()
            # A directory opens for no writer, also for root.
            lock.mkdir()
            # The count of chunks stays, so only the status shows the change.
            (changed / "a.py").unlink()
            (changed / "a.md").write_text("# First\n\nText.\n")
            assert not kept.refresh()
            after = kept.status()
            # The index that nobody could refresh is the one that waits longest.
            assert after.last_finished == before.last_round
            assert after.incomplete and not before.incomplete
            assert signature(after) != signature(before)
            assert "languages: 1 markdown\n" in tools.index_status({})
        finally:
            tools.close()


def _lock_of(tree: Path) -> Path:
    from ish.adapters.vector_store.sqlite._lock import lock_file

    return lock_file(bootstrap.catalog(Settings()).path_for(tree))

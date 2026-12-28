"""Test what the front ends say of the paths of ``watch_trees`` and of the daemon."""

import errno
import os
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.channel import _daemon_lock
from ish.application.ports.daemon import Phase, Problem, ProblemKind, TreeState
from ish.application.progress import READ
from ish.interfaces import daemon_control as control
from ish.interfaces import processes
from ish.interfaces.processes import IshProcess, Role

NOW = 1_800_000_000.0


class TestThePaths:
    def test_two_spellings_of_one_folder_are_one_path(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        spelled = tmp_path / "specs" / ".." / "fw"
        monkeypatch.setenv("ISH_WATCH_TREES", f"{tmp_path / 'fw'},{spelled}")
        assert control.watched() == [(tmp_path / "fw").resolve()]

    @pytest.mark.skipif(os.name == "nt", reason="a link needs a right on Windows")
    def test_a_folder_and_a_link_to_it_are_one_path(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        fw, link = tmp_path / "fw", tmp_path / "link"
        fw.mkdir()
        link.symlink_to(fw)
        monkeypatch.setenv("ISH_WATCH_TREES", f"{link},{fw}")
        assert control.watched() == [fw.resolve()]


class TestTheLineOfAPath:
    @pytest.fixture()
    def fw(self, tmp_path: Path) -> Path:
        (tmp_path / "fw" / "inner").mkdir(parents=True)
        return tmp_path / "fw"

    def test_an_index_that_the_daemon_leaves_says_so(self, fw: Path) -> None:
        problem = Problem(ProblemKind.LEFT, {"said": "A newer ish wrote it."})
        line = control.watched_line(fw, [TreeState(fw, problem=problem)], NOW)
        assert "A newer ish wrote it." in line

    def test_it_says_when_the_index_was_checked(self, fw: Path) -> None:
        line = control.watched_line(fw, [TreeState(fw, checked=NOW - 40)], NOW)
        assert "40 s ago" in line and str(fw) not in line

    def test_a_folder_that_is_gone(self, fw: Path) -> None:
        gone = fw.parent / "gone"
        state = TreeState(gone, checked=NOW)
        assert control.watched_line(gone, [state], NOW) == "Folder is gone"
        gone.write_text("a file")
        for path in (gone, gone / "inner"):
            assert control.watched_line(path, [], NOW) == "Folder is gone"

    def test_a_folder_that_the_daemon_gives_no_index_for(self, fw: Path) -> None:
        other = TreeState(fw.parent / "other", checked=NOW)
        assert control.watched_line(fw, [other], NOW) == control.NO_WORD
        assert control.watched_line(fw, [], NOW) == control.NO_WORD

    def test_a_folder_inside_an_index_names_the_nearest_one(self, fw: Path) -> None:
        states = [TreeState(fw, checked=NOW - 40), TreeState(fw.parent, checked=NOW)]
        for given in (states, states[::-1]):
            line = control.watched_line(fw / "inner", given, NOW)
            assert line.startswith(f"{processes.shown(fw)}: ")
            assert "40 s ago" in line

    def test_of_several_indexes_the_one_that_needs_a_look_shows(self, fw: Path) -> None:
        """A path can hold the index of each folder below it."""
        new = TreeState(fw, checked=NOW)
        old = TreeState(fw / "old", checked=NOW - 7200)
        broken = Problem(ProblemKind.LEFT, {"said": "A newer ish wrote it."})
        busy = TreeState(fw / "busy", Phase.REFRESHING, READ, 1, 9, checked=NOW)
        failed = TreeState(fw / "failed", problem=broken)
        for state in (old, busy, failed):
            state.tree.mkdir()
        for states, shown in (
            ([new, old], old),
            ([new, old, busy], busy),
            ([new, busy, old, failed], failed),
        ):
            line = control.watched_line(fw, states, NOW)
            assert line.startswith(f"{processes.shown(shown.tree)}: ")

    def test_another_checkout_says_nothing_of_the_path(
        self, fw: Path, monkeypatch
    ) -> None:
        """A failed worktree inside the main checkout hid that this one is current."""
        side, library = fw / "side", fw / "library"
        checkouts = {
            fw: (fw / ".git", fw),
            side: (fw / ".git", side),
            library: (library / ".git", library),
        }
        for folder in (side, library):
            folder.mkdir()
        monkeypatch.setattr(bootstrap, "repository_identity", checkouts.__getitem__)
        problem = Problem(ProblemKind.LEFT, {"said": "A newer ish wrote it."})
        main = TreeState(fw, checked=NOW - 40)
        failed = [TreeState(tree, problem=problem) for tree in (side, library)]
        line = control.watched_line(fw, [failed[0], main], NOW)
        assert "40 s ago" in line and str(side) not in line
        assert control.watched_line(fw, failed[:1], NOW) == control.NO_WORD
        # The index of the main checkout does not hold the worktree.
        assert control.watched_line(side, [main], NOW) == control.NO_WORD
        assert "A newer ish" in control.watched_line(side, [main, failed[0]], NOW)
        # A path also means a repository of its own inside it, such as a submodule.
        line = control.watched_line(fw, [main, *failed], NOW)
        assert line.startswith(f"{processes.shown(library)}: ")

    def test_an_index_above_in_no_repository_holds_the_path(
        self, fw: Path, monkeypatch
    ) -> None:
        """A folder of several repositories can have one index."""
        above = fw.parent
        checkouts = {fw: (fw / ".git", fw), above: (None, None)}
        monkeypatch.setattr(bootstrap, "repository_identity", checkouts.__getitem__)
        line = control.watched_line(fw, [TreeState(above, checked=NOW - 40)], NOW)
        assert line.startswith(f"{processes.shown(above)}: ")
        assert "40 s ago" in line

    def test_an_index_of_a_folder_that_is_gone_does_not_show(self, fw: Path) -> None:
        gone = TreeState(fw / "gone", problem=Problem(ProblemKind.DISK, {"said": "x"}))
        line = control.watched_line(fw, [gone, TreeState(fw, checked=NOW - 40)], NOW)
        assert "40 s ago" in line

    def test_a_folder_that_the_user_may_not_open_is_not_gone(
        self, fw: Path, monkeypatch
    ) -> None:
        """One such index ended ``ish watch`` with an error, or did not show."""
        closed, look = fw / "inner", os.stat

        def refuse(path, **more):
            if path == closed:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return look(path, **more)

        monkeypatch.setattr(os, "stat", refuse)
        failed = TreeState(closed, problem=Problem(ProblemKind.DISK, {"said": "x"}))
        states = [TreeState(fw, checked=NOW), failed]
        line = control.watched_line(fw, states, NOW)
        assert line.startswith(f"{processes.shown(closed)}: index failed")
        # The path of the list can be such a folder too.
        assert control.watched_line(closed, states, NOW).startswith("index failed")


class TestWhetherADaemonRuns:
    def test_the_lock_says_so_also_for_one_with_no_path(self) -> None:
        assert not control.daemon_runs()
        lock = bootstrap.build_daemon_lock()
        assert lock.take()
        assert control.daemon_runs()
        lock.free()
        assert not control.daemon_runs()

    def test_the_processes_say_so_where_the_disk_has_no_locks(
        self, monkeypatch
    ) -> None:
        def no_locks(descriptor: int) -> bool:
            raise OSError(errno.ENOLCK, "no locks")

        lock = bootstrap.build_daemon_lock()
        assert lock.take()
        lock.free()
        monkeypatch.setattr(_daemon_lock, "take", no_locks)
        for roles, runs in (
            (None, False),
            ([], False),
            ([Role.MCP], False),
            ([Role.MCP, Role.DAEMON], True),
        ):
            found = roles and [
                IshProcess(7, "host", 6, 1.0, 1, None, None, role=role)
                for role in roles
            ]
            monkeypatch.setattr(processes, "ish_processes", lambda found=found: found)
            assert control.daemon_runs() is runs

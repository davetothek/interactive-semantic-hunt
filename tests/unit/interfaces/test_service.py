"""Test what the front ends say of the paths of ``watch_trees`` and of the daemon."""

import errno
import os
import time
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.channel import _daemon_lock
from ish.interfaces import heartbeat
from ish.interfaces import service as services
from ish.interfaces.service import Kept


def keep(tree: Path, pid: int, **said) -> None:
    status = heartbeat.Status(tree=tree, pid=pid, updated=time.time(), **said)
    heartbeat.write(heartbeat.status_for(tree), status)


class TestThePaths:
    def test_two_spellings_of_one_folder_are_one_path(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        spelled = tmp_path / "specs" / ".." / "fw"
        monkeypatch.setenv("ISH_WATCH_TREES", f"{tmp_path / 'fw'},{spelled}")
        assert services.watched() == [(tmp_path / "fw").resolve()]

    @pytest.mark.skipif(os.name == "nt", reason="a link needs a right on Windows")
    def test_a_folder_and_a_link_to_it_are_one_path(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        fw, link = tmp_path / "fw", tmp_path / "link"
        fw.mkdir()
        link.symlink_to(fw)
        monkeypatch.setenv("ISH_WATCH_TREES", f"{link},{fw}")
        assert services.watched() == [fw.resolve()]

    def test_a_server_that_leaves_an_index_says_so(self) -> None:
        tree = Path("/fw")
        status = heartbeat.Status(tree=tree, pid=7, updated=1.0, left={tree: "why"})
        assert services.describe(Kept(tree, status), 1.0) == (
            "ish-daemon 7, waiting, leaves an index as it is"
        )

    def test_each_tree_with_what_keeps_it_and_the_others(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        now = time.time()
        fw, specs, gone = (tmp_path / name for name in ("fw", "specs", "gone"))
        inner = fw / "inner"
        inner.mkdir(parents=True)
        specs.mkdir()
        keep(fw, 7, last_finished=now - 40)
        keep(tmp_path / "other", 8)
        found = services.kept([fw, specs, gone, inner], now)
        assert [(k.tree.name, k.status.pid if k.status else None) for k in found] == [
            ("fw", 7),
            ("specs", None),
            ("gone", None),
            ("inner", None),
            ("other", 8),
        ]
        assert [services.describe(item, now) for item in found] == [
            "ish-daemon 7, waiting, last refresh 40 s ago",
            "not kept current",
            "no folder is at this path now",
            f"inside {fw}, which ish-daemon keeps",
            "ish-daemon 8, waiting",
        ]


class TestWhetherADaemonRuns:
    def test_the_lock_says_so_also_for_one_with_no_path(self) -> None:
        assert not services.daemon_runs()
        lock = bootstrap.build_daemon_lock()
        assert lock.take()
        assert services.daemon_runs()
        lock.free()
        assert not services.daemon_runs()

    def test_the_status_files_say_so_where_the_disk_has_no_locks(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        def no_locks(descriptor: int) -> bool:
            raise OSError(errno.ENOLCK, "no locks")

        lock = bootstrap.build_daemon_lock()
        assert lock.take()
        lock.free()
        monkeypatch.setattr(_daemon_lock, "take", no_locks)
        monkeypatch.setattr(heartbeat, "alive", lambda pid: True)
        assert not services.daemon_runs()
        keep(tmp_path, 7)
        assert services.daemon_runs()

"""Test the status file ish-daemon keeps written, and the nudge beside it."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from ish.interfaces import heartbeat
from ish.interfaces.heartbeat import Status, status_for


def _status(tree: Path, **more) -> Status:
    fields: dict = {"tree": tree, "pid": 4242, "updated": time.time()}
    fields.update(more)
    return Status(**fields)


class TestWhereTheFilesLive:
    def test_the_runtime_dir_is_used(self) -> None:
        where = heartbeat.runtime_dir({"XDG_RUNTIME_DIR": "/run/user/7"})
        assert where == Path("/run/user/7/ish")

    def test_without_a_runtime_dir_the_temp_dir_is_used(self) -> None:
        where = heartbeat.runtime_dir({})
        assert where.name.startswith("ish-")
        assert where.parent == Path(tempfile.gettempdir())

    def test_the_name_follows_the_tree(self, tmp_path: Path) -> None:
        path = status_for(tmp_path)
        assert path.name.startswith(tmp_path.name[: heartbeat.NAME_CHARS])
        assert path.suffix == ".status"
        assert heartbeat.nudge_for(tmp_path).suffix == ".refresh"
        assert heartbeat.nudge_for(tmp_path).stem == path.stem

    def test_a_long_name_is_cut(self, tmp_path: Path) -> None:
        name = status_for(tmp_path / ("x" * 100)).name
        assert len(name) == heartbeat.NAME_CHARS + len("-") + 12 + len(".status")

    def test_the_root_has_a_name(self) -> None:
        assert status_for(Path("/")).name.startswith("root-")

    def test_two_trees_of_one_name_stay_apart(self, tmp_path: Path) -> None:
        assert status_for(tmp_path / "a" / "proj") != status_for(
            tmp_path / "b" / "proj"
        )


class TestWriteAndRead:
    def test_what_is_written_is_read(self, tmp_path: Path) -> None:
        path = tmp_path / "run" / "x.status"
        status = _status(
            tmp_path,
            repository=tmp_path / ".git",
            checkout=tmp_path,
            refresh_seconds=30.0,
            refreshing="Reading 3 of 9 files",
            last_finished=12.5,
            last_round=14.5,
            incomplete=True,
            stage="read",
            done=3,
            total=9,
            step_tree=tmp_path / "sub",
        )
        heartbeat.write(path, status)
        assert heartbeat.read(path) == status
        assert list(path.parent.glob("*.tmp")) == []

    def test_none_stays_none(self, tmp_path: Path) -> None:
        path = tmp_path / "x.status"
        heartbeat.write(path, _status(tmp_path))
        back = heartbeat.read(path)
        assert back is not None
        assert back.repository is None
        assert back.checkout is None
        assert back.refreshing is None
        assert back.last_finished is None
        assert (back.stage, back.done, back.total, back.step_tree) == (
            None,
            0,
            0,
            None,
        )

    def test_an_older_server_changes_an_index_at_its_last_refresh(
        self, tmp_path: Path
    ) -> None:
        """Its status names no end of a round that left an index out."""
        path = tmp_path / "x.status"
        path.write_text('{"tree": "/t", "pid": 1, "updated": 2, "last_finished": 3}')
        back = heartbeat.read(path)
        assert back is not None
        assert (back.last_round, back.last_change, back.incomplete) == (
            None,
            3.0,
            False,
        )

    def test_a_count_of_null_reads_as_zero(self, tmp_path: Path) -> None:
        """int(None) failed, and the server read as dead."""
        path = tmp_path / "x.status"
        path.write_text(
            '{"tree": "/t", "pid": 1, "updated": 2.0, "done": null, "total": null}'
        )
        back = heartbeat.read(path)
        assert back is not None
        assert (back.done, back.total) == (0, 0)

    def test_the_directory_is_private(self, tmp_path: Path) -> None:
        path = tmp_path / "run" / "x.status"
        heartbeat.write(path, _status(tmp_path))
        assert (path.parent.stat().st_mode & 0o777) == 0o700

    def test_a_missing_file_is_no_status(self, tmp_path: Path) -> None:
        assert heartbeat.read(tmp_path / "none") is None

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "{",
            "[]",
            "42",
            '{"tree": "/x"}',
            '{"tree": "/x", "pid": "many", "updated": 1}',
        ],
    )
    def test_a_file_of_another_shape_is_no_status(self, tmp_path: Path, text) -> None:
        path = tmp_path / "x.status"
        path.write_text(text)
        assert heartbeat.read(path) is None

    def test_removing_takes_the_file_away_or_finds_none(self, tmp_path: Path) -> None:
        heartbeat.remove(tmp_path / "none")
        path = tmp_path / "x.status"
        path.write_text("{}")
        heartbeat.remove(path)
        assert not path.exists()


class TestFreshness:
    def test_a_recent_status_is_fresh(self, tmp_path: Path) -> None:
        status = _status(tmp_path, updated=1000.0)
        assert status.fresh(now=1000.0 + heartbeat.STALE_SECONDS - 1)

    def test_an_old_status_is_stale(self, tmp_path: Path) -> None:
        status = _status(tmp_path, updated=1000.0)
        assert not status.fresh(now=1000.0 + heartbeat.STALE_SECONDS)

    def test_the_clock_is_read_when_none_is_given(self, tmp_path: Path) -> None:
        assert _status(tmp_path).fresh()
        assert not _status(tmp_path, updated=0.0).fresh()


class TestWhatTheRefreshReaches:
    """Mirror the rule of a refresh: every tree below, and every checkout.

    One server keeps a repository current, worktrees included, wherever
    they are. A path in another repository is reached only under the
    tree of the server.
    """

    def test_the_tree_and_what_is_below_it(self, tmp_path: Path) -> None:
        status = _status(tmp_path)
        assert status.covers(tmp_path, None)
        assert status.covers(tmp_path / "a" / "b", None)
        assert not status.covers(tmp_path.parent, None)
        assert not status.covers(tmp_path.parent / "other", None)

    def test_the_same_checkout(self, tmp_path: Path) -> None:
        status = _status(tmp_path, repository=tmp_path / ".git", checkout=tmp_path)
        assert status.covers(tmp_path / "src", tmp_path / ".git")

    def test_a_worktree_under_the_tree_is_reached(self, tmp_path: Path) -> None:
        worktree = tmp_path / ".claude" / "worktrees" / "feature"
        status = _status(tmp_path, repository=tmp_path / ".git", checkout=tmp_path)
        assert status.covers(worktree / "src", tmp_path / ".git")

    def test_a_worktree_beside_the_tree_is_reached(self, tmp_path: Path) -> None:
        """git puts a worktree beside the checkout unless told otherwise."""
        main = tmp_path / "main"
        status = _status(main, repository=main / ".git", checkout=main)
        assert status.covers(tmp_path / "feature" / "src", main / ".git")

    def test_another_repository_is_reached_only_under_the_tree(
        self, tmp_path: Path
    ) -> None:
        status = _status(tmp_path, repository=tmp_path / ".git", checkout=tmp_path)
        assert status.covers(tmp_path / "spec", tmp_path / ".git" / "modules" / "spec")
        other = tmp_path.parent / "other"
        assert not status.covers(other, other / ".git")

    def test_a_server_outside_git_reaches_only_what_is_below(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        assert _status(tmp_path).covers(repo / "src", repo / ".git")
        other = tmp_path.parent / "other"
        assert not _status(tmp_path).covers(other, other / ".git")

    def test_a_path_outside_git_is_reached_under_the_tree(self, tmp_path: Path) -> None:
        status = _status(tmp_path, repository=tmp_path / ".git", checkout=tmp_path)
        assert status.covers(tmp_path / "plain", None)
        assert not status.covers(tmp_path.parent / "plain", None)


class TestFind:
    def test_the_server_of_the_tree_above_is_found(self, tmp_path: Path) -> None:
        heartbeat.write(status_for(tmp_path), _status(tmp_path))
        found = heartbeat.find(tmp_path / "a" / "b")
        assert found is not None
        assert found.tree == tmp_path
        assert heartbeat.find(tmp_path) is not None

    def test_the_server_of_the_repository_is_found_from_another_checkout(
        self, tmp_path: Path
    ) -> None:
        main, feature = tmp_path / "main", tmp_path / "feature"
        status = _status(main, repository=main / ".git", checkout=main)
        heartbeat.write(status_for(main), status)
        found = heartbeat.find(feature / "src", main / ".git")
        assert found is not None
        assert found.tree == main
        assert heartbeat.find(feature / "src", feature / ".git") is None

    def test_the_nearest_tree_wins(self, tmp_path: Path) -> None:
        heartbeat.write(status_for(tmp_path), _status(tmp_path, pid=1))
        heartbeat.write(status_for(tmp_path / "a"), _status(tmp_path / "a", pid=2))
        below = heartbeat.find(tmp_path / "a" / "b")
        beside = heartbeat.find(tmp_path / "c")
        assert below is not None and below.pid == 2
        assert beside is not None and beside.pid == 1

    def test_a_stale_server_is_read_past(self, tmp_path: Path) -> None:
        heartbeat.write(status_for(tmp_path), _status(tmp_path, updated=0.0))
        assert heartbeat.find(tmp_path / "a") is None

    def test_nothing_is_found_without_a_server(self, tmp_path: Path) -> None:
        assert heartbeat.find(tmp_path) is None


class TestKeepers:
    """Verify the one answer to which trees a live server keeps current."""

    def test_each_tree_gets_its_own_server(self, tmp_path: Path) -> None:
        a, b = tmp_path / "a", tmp_path / "b"
        heartbeat.write(status_for(a), _status(a))
        found = heartbeat.keepers({a: None, b: None})
        assert found.kept == {a}
        assert found.unkept == [b]
        assert found.servers[a] is not None and found.servers[a].tree == a

    def test_a_parent_of_kept_trees_is_kept_though_no_server_covers_it(
        self, tmp_path: Path
    ) -> None:
        a, b = tmp_path / "a", tmp_path / "b"
        heartbeat.write(status_for(a), _status(a, pid=1))
        heartbeat.write(status_for(b), _status(b, pid=2))
        assert heartbeat.find(tmp_path) is None
        assert heartbeat.keepers({a: None, b: None}).unkept == []

    def test_a_stale_server_keeps_nothing(self, tmp_path: Path) -> None:
        heartbeat.write(
            status_for(tmp_path),
            _status(tmp_path, updated=time.time() - heartbeat.STALE_SECONDS - 1),
        )
        assert heartbeat.keepers({tmp_path: None}).unkept == [tmp_path]

    def test_the_index_directory_must_match(self, tmp_path: Path) -> None:
        heartbeat.write(status_for(tmp_path), _status(tmp_path, index=tmp_path / "i"))
        found = heartbeat.keepers({tmp_path: None}, index=tmp_path / "other")
        assert found.kept == frozenset()

    def test_a_server_keeps_no_index_that_it_leaves(self, tmp_path: Path) -> None:
        a, b = tmp_path / "a", tmp_path / "b"
        heartbeat.write(status_for(tmp_path), _status(tmp_path, left={a: "why"}))
        found = heartbeat.keepers({a: None, b: None})
        assert (found.unkept, found.kept) == ([a], {b})
        assert heartbeat.keepers({a: None}, leaving=True).kept == {a}

    def test_a_folder_of_an_index_that_a_server_leaves_is_not_kept(
        self, tmp_path: Path
    ) -> None:
        """The status names the tree of the index, not each folder in it."""
        folder = tmp_path / "a" / "src"
        status = _status(tmp_path, left={tmp_path / "a": "why"})
        heartbeat.write(status_for(tmp_path), status)
        found = heartbeat.keepers({folder: None}, index_of=lambda tree: tree.parent)
        assert found.unkept == [folder]

    def test_another_server_can_keep_what_one_leaves(self, tmp_path: Path) -> None:
        a = tmp_path / "a"
        heartbeat.write(status_for(a), _status(a, pid=1, left={a: "why"}))
        heartbeat.write(status_for(tmp_path), _status(tmp_path, pid=2))
        server = heartbeat.keepers({a: None}).servers[a]
        assert server is not None and server.pid == 2

    def test_a_server_that_leaves_nothing_needs_no_look_at_the_index(
        self, tmp_path: Path
    ) -> None:
        heartbeat.write(status_for(tmp_path), _status(tmp_path))

        def index_of(tree: Path) -> Path:
            raise AssertionError("the catalog was read")

        assert heartbeat.keepers({tmp_path: None}, index_of=index_of).kept

    def test_each_server_is_nudged_once(self, tmp_path: Path) -> None:
        a = tmp_path / "a"
        heartbeat.write(status_for(tmp_path), _status(tmp_path))
        found = heartbeat.keepers({a: None, tmp_path: None, tmp_path / "b": None})
        asked = found.nudge()
        assert [status.tree for status in asked] == [tmp_path]
        assert heartbeat.nudge_for(tmp_path).exists()
        assert not heartbeat.nudge_for(a).exists()


class TestTheIndexOfTheServer:
    """A client defers only to a server that writes its own index directory.

    A server of the default directory kept a tree current, and an index
    asked for in another directory read the server's status and built
    nothing: "The index holds 0 chunks".
    """

    def test_a_server_of_another_directory_is_read_past(self, tmp_path: Path) -> None:
        status = _status(tmp_path, index=tmp_path / "default")
        heartbeat.write(status_for(tmp_path), status)
        assert heartbeat.find(tmp_path, index=tmp_path / "other") is None
        assert heartbeat.find(tmp_path, index=tmp_path / "default") is not None

    def test_a_server_that_names_none_writes_the_default(self, tmp_path: Path) -> None:
        heartbeat.write(status_for(tmp_path), _status(tmp_path))
        default = tmp_path / "default"
        assert heartbeat.find(tmp_path, index=default, default_index=default)
        assert (
            heartbeat.find(tmp_path, index=tmp_path / "other", default_index=default)
            is None
        )
        assert heartbeat.find(tmp_path, index=tmp_path / "other") is None

    def test_the_directory_survives_a_write_and_a_read(self, tmp_path: Path) -> None:
        heartbeat.write(status_for(tmp_path), _status(tmp_path, index=tmp_path / "i"))
        found = heartbeat.find(tmp_path)
        assert found is not None and found.index == tmp_path / "i"


class TestWhatAServerLeaves:
    def test_it_survives_a_write_and_a_read(self, tmp_path: Path) -> None:
        path = tmp_path / "x.status"
        heartbeat.write(path, _status(tmp_path, left={tmp_path / "a": "why"}))
        found = heartbeat.read(path)
        assert found is not None and found.left == {tmp_path / "a": "why"}

    def test_the_status_of_a_release_with_no_such_field_is_read(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "x.status"
        heartbeat.write(path, _status(tmp_path))
        held = json.loads(path.read_text())
        del held["left"]
        path.write_text(json.dumps(held))
        found = heartbeat.read(path)
        assert found is not None and found.left == {}


class TestStatuses:
    def test_without_the_directory_there_is_nothing(self, tmp_path: Path) -> None:
        env = {"XDG_RUNTIME_DIR": str(tmp_path / "none")}
        assert heartbeat.statuses(env) == []

    def test_every_readable_status_is_listed(self, tmp_path: Path) -> None:
        env = {"XDG_RUNTIME_DIR": str(tmp_path)}
        heartbeat.write(status_for(tmp_path / "a", env), _status(tmp_path / "a"))
        heartbeat.write(status_for(tmp_path / "b", env), _status(tmp_path / "b"))
        (heartbeat.runtime_dir(env) / "broken.status").write_text("{")
        trees = {status.tree for status in heartbeat.statuses(env)}
        assert trees == {tmp_path / "a", tmp_path / "b"}


class TestNudge:
    def test_a_nudge_is_left_and_taken(self, tmp_path: Path) -> None:
        path = heartbeat.nudge(tmp_path)
        assert path == heartbeat.nudge_for(tmp_path)
        assert path.exists()
        assert heartbeat.take_nudge(path) is True
        assert not path.exists()
        assert heartbeat.take_nudge(path) is False


class TestAlive:
    def test_this_process_is_alive(self) -> None:
        assert heartbeat.alive(os.getpid())

    def test_a_process_that_ended_is_dead(self) -> None:
        ended = subprocess.Popen([sys.executable, "-c", "pass"])
        ended.wait()
        assert not heartbeat.alive(ended.pid)

    def test_no_pid_is_dead(self) -> None:
        assert not heartbeat.alive(0)
        assert not heartbeat.alive(-1)

    def test_windows_gets_no_signal(self, monkeypatch) -> None:
        """Signal 0 is ctrl+c there."""
        sent: list[tuple[int, int]] = []
        monkeypatch.setattr(heartbeat, "on_windows", lambda: True)
        monkeypatch.setattr(heartbeat.os, "kill", lambda *given: sent.append(given))
        assert heartbeat.alive(12345) and not heartbeat.alive(0)
        assert sent == []

    def test_a_process_of_another_user_counts_as_alive(self, monkeypatch) -> None:
        def refused(pid, sig):
            raise PermissionError

        monkeypatch.setattr(heartbeat.os, "kill", refused)
        assert heartbeat.alive(12345)

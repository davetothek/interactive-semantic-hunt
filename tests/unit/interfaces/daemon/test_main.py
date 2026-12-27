"""Test the command line of ish-daemon, its start, and its end."""

import builtins
import errno
import io
import logging
import os
import runpy
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest

from ish import bootstrap
from ish.adapters.channel import _daemon_lock
from ish.application.keeping import LIST_SECONDS, Keeping
from ish.application.ports.indexer import Owner, Plan, StepCallback
from ish.interfaces import daemon, heartbeat, signals
from ish.settings import user_config_path
from tests.kept_paths import at_once
from tests.unit.application.test_keeping import FakeIndexer


def interrupted(*_given) -> None:
    raise KeyboardInterrupt


class Indexer(FakeIndexer):
    """Plan each path as itself, and end the daemon after the last of *paths*."""

    def __init__(self, *paths: Path) -> None:
        super().__init__()
        self.plans = {
            path: Plan(path, (Owner(path, None, 30.0),), interval=30.0)
            for path in paths
        }
        self.refreshes[paths[-1]] = self.last
        self.seen: list[heartbeat.Status] = []
        self.stopped: list[bool] = []

    def last(self, _on_step: StepCallback) -> None:
        # The thread of the status files wrote one for each path by now, or
        # it does so soon.
        deadline = time.monotonic() + 30
        while len(self.seen) < len(self.plans) and time.monotonic() < deadline:
            self.seen = list(heartbeat.statuses())
        raise KeyboardInterrupt

    def stop(self) -> None:
        self.stopped.append(bool(heartbeat.statuses()))


@pytest.fixture(autouse=True)
def log_again():
    """Put the handlers and the level of the log back."""
    logger = logging.getLogger("ish")
    before = logger.handlers[:], logger.level, logger.propagate
    yield
    logger.handlers[:], logger.level, logger.propagate = before


@pytest.fixture()
def serve(monkeypatch) -> Callable[..., Indexer]:
    """Let the daemon keep the given paths, over a fake indexer.

    The work runs on the thread of the daemon, so an interrupt in it ends it.
    """
    monkeypatch.setattr(daemon, "Keeping", partial(Keeping, start=at_once))

    def keep(*paths: Path) -> Indexer:
        made = Indexer(*paths)
        monkeypatch.setenv("ISH_WATCH_TREES", ",".join(map(str, paths)))
        monkeypatch.setattr(bootstrap, "build_indexer", lambda verbosity=0: made)
        return made

    return keep


class TestTheRun:
    def test_it_keeps_each_path_and_leaves_no_file(self, serve, tmp_path: Path) -> None:
        one, two = tmp_path / "one", tmp_path / "two"
        indexer = serve(one, two)
        assert daemon.main([]) == 0
        assert indexer.visited == [one, two]
        assert {status.tree for status in indexer.seen} == {one, two}
        # One stop for each of the two children.
        assert indexer.stopped == [True, True]
        assert heartbeat.statuses() == []

    def test_a_second_interrupt_also_takes_the_files_away(
        self, serve, tmp_path: Path, monkeypatch
    ) -> None:
        """It can end the wait for the children."""
        indexer = serve(tmp_path)
        monkeypatch.setattr(indexer, "stop", interrupted)
        assert daemon.main([]) == 0
        assert heartbeat.statuses() == []

    def test_verbose_logs_more(self, serve, tmp_path: Path, capsys) -> None:
        serve(tmp_path)
        assert daemon.main(["-v"]) == 0
        assert "Keeping 1 paths current" in capsys.readouterr().err

    def test_the_module_runs_it(self, monkeypatch, capsys) -> None:
        monkeypatch.setattr(sys, "argv", ["ish-daemon"])
        with pytest.raises(SystemExit) as left:
            runpy.run_module("ish.interfaces.daemon", run_name="__main__")
        assert left.value.code == 0
        assert "watch_trees names no path" in capsys.readouterr().err


class TestTheEndBySignal:
    def test_a_termination_leaves_like_an_interrupt(self, monkeypatch) -> None:
        # The handler ignores each later SIGTERM. Keep the test process
        # as it was.
        monkeypatch.setattr(signals.signal, "signal", lambda *_args: None)
        with pytest.raises(KeyboardInterrupt):
            signals.exit_on_signal(15, None)

    def test_the_handler_is_installed_on_the_main_thread_only(
        self, serve, tmp_path: Path, monkeypatch
    ) -> None:
        installed: list[object] = []
        monkeypatch.setattr(
            signals.signal, "signal", lambda signum, handler: installed.append(handler)
        )
        serve(tmp_path)
        assert daemon.main([]) == 0
        assert installed == [signals.exit_on_signal]
        installed.clear()
        serve(tmp_path)
        thread = threading.Thread(target=lambda: daemon.main([]))
        thread.start()
        thread.join(30)
        assert installed == []


class TestWhatItKeeps:
    def test_a_file_of_the_directory_it_starts_in_names_nothing(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """A service with no tree kept the home directory, every file of the user."""
        (tmp_path / "ish.toml").write_text("limit = [")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(Keeping, "run", interrupted)
        assert daemon.main([]) == 0
        said = capsys.readouterr().err
        assert "watch_trees names no path. Add one: ish watch PATH" in said

    def test_a_config_nobody_can_read_is_one_line(self, capsys) -> None:
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text("limit = [")
        assert daemon.main([]) == 1
        said = capsys.readouterr().err
        assert said.startswith("ish-daemon: ") and said.count("\n") == 1

    def test_a_file_with_the_old_option_says_what_to_write(
        self, tmp_path: Path, capsys
    ) -> None:
        """The trees of such a file get no refresh, so a person must hear of it."""
        user_config_path().parent.mkdir(parents=True, exist_ok=True)
        user_config_path().write_text(f"serve_trees = ['{tmp_path}']\n")
        assert daemon.main([]) == 0
        said = capsys.readouterr().err
        assert "Ignore unknown option 'serve_trees' in" in said
        assert "Add one: ish watch PATH" in said

    def test_it_takes_a_change_of_the_file_with_no_restart(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        """A file with a mistake, and a list that is empty, end nothing."""
        one, two = tmp_path / "one", tmp_path / "two"
        one.mkdir()
        two.mkdir()
        indexer = FakeIndexer()
        indexer.plans = {
            path: Plan(path, (Owner(path, None, 1000.0),), interval=1000.0)
            for path in (one, two)
        }
        watch_list = bootstrap.build_watch_list()
        watch_list.add(one)
        good = user_config_path().read_text()
        now = [0.0]
        seen: list[set[Path]] = []

        def change() -> None:
            seen.append(set(made[0].plans()))
            now[0] += LIST_SECONDS
            step = len(seen)
            if step == 1:
                watch_list.add(two)
            elif step == 2:
                user_config_path().write_text("watch_trees = [")
            elif step == 3:
                user_config_path().write_text(good)
            elif step == 4:
                watch_list.remove(one)
            elif step == 5:
                watch_list.add(two)
            else:
                raise KeyboardInterrupt

        made: list[Keeping] = []

        def keeping(*given) -> Keeping:
            made.append(Keeping(*given, clock=lambda: now[0]))
            # The loop waits only when nothing is due.
            monkeypatch.setattr(made[0]._wake, "wait", lambda _seconds: change())
            return made[0]

        monkeypatch.setattr(daemon, "Keeping", keeping)
        monkeypatch.setattr(bootstrap, "build_indexer", lambda verbosity=0: indexer)
        assert daemon.main([]) == 0
        assert seen == [{one}, {one, two}, {one, two}, {one}, set(), {two}]

    @pytest.mark.parametrize("line", [["--once"], ["--service"], ["/p/tree"]])
    def test_an_argument_of_ish_serve_is_an_error(self, line, capsys) -> None:
        with pytest.raises(SystemExit) as left:
            daemon.main(line)
        assert left.value.code == 2
        assert "unrecognized arguments" in capsys.readouterr().err


class TestAnotherDaemon:
    @pytest.mark.parametrize("dead", [False, True])
    def test_a_second_one_steps_aside_for_a_live_one(
        self, serve, tmp_path: Path, monkeypatch, capsys, dead: bool
    ) -> None:
        monkeypatch.setattr(heartbeat, "alive", lambda pid: not dead)
        indexer = serve(tmp_path)
        other = tmp_path / "other"
        pid = os.getpid() + 1
        status = heartbeat.Status(tree=other, pid=pid, updated=time.time())
        heartbeat.write(heartbeat.status_for(other), status)
        assert daemon.main([]) == 0
        said = capsys.readouterr().err
        assert (f"The process {pid} keeps {other} current" in said) is not dead
        assert indexer.stopped == ([True, True] if dead else [])

    def test_the_second_of_two_that_start_at_once_ends(
        self, serve, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """Neither has a status file yet, so both stayed."""
        monkeypatch.setattr(daemon, "LOCK_SECONDS", 0.0)
        indexer = serve(tmp_path)
        first = bootstrap.build_daemon_lock()
        assert first.take()
        assert daemon.main([]) == 0
        assert "Another ish daemon runs" in capsys.readouterr().err
        assert indexer.asked == []
        first.free()
        assert daemon.main([]) == 0
        assert indexer.visited == [tmp_path]
        # The end of a daemon lets the next one start.
        assert not first.taken()

    def test_it_waits_for_a_daemon_that_ends_now(self, tmp_path: Path) -> None:
        """At a restart, the old one can hold the lock for a moment more."""
        waits: list[float] = []

        def take(seconds: float) -> bool:
            waits.append(seconds)
            return seconds > 0

        assert daemon._refused(tmp_path, take) is None
        assert waits == [daemon.LOCK_SECONDS]

    def test_it_starts_where_the_disk_has_no_locks(
        self, serve, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        def no_locks(descriptor: int) -> bool:
            raise OSError(errno.ENOLCK, "no locks")

        monkeypatch.setattr(_daemon_lock, "take", no_locks)
        indexer = serve(tmp_path)
        assert daemon.main([]) == 0
        assert indexer.visited == [tmp_path]
        assert "Start no second ish daemon." in capsys.readouterr().err


FILE_CALLS = [
    *((os, name) for name in ("stat", "lstat", "scandir", "listdir", "readlink")),
    *((os, name) for name in ("open", "access", "mkdir", "unlink", "chdir")),
    (io, "open"),
    (builtins, "open"),
    (os.path, "realpath"),
    (os.path, "exists"),
    (os.path, "isdir"),
    (os.path, "isfile"),
]


class TestNoFileOfATree:
    """A network disk that does not answer stopped the program that keeps it."""

    def test_the_daemon_asks_the_disk_nothing_about_a_path(
        self, serve, tmp_path: Path, monkeypatch
    ) -> None:
        tree = tmp_path / "a-tree-on-a-dead-disk"
        asked: list[tuple[str, str]] = []

        def guard(module, name: str) -> None:
            real = getattr(module, name)

            def call(path=".", *given, **named):
                # The name of a status file starts with the name of the tree.
                if str(tree) in str(path):
                    asked.append((name, str(path)))
                    raise OSError("the disk does not answer")
                return real(path, *given, **named)

            monkeypatch.setattr(module, name, call)

        indexer = serve(tree, tree / "inner")
        indexer.refreshes[tree] = indexer.last
        indexer.plans.pop(tree / "inner")
        for module, name in FILE_CALLS:
            guard(module, name)
        with pytest.raises(OSError, match="does not answer"):
            tree.is_dir()
        asked.clear()
        code = daemon.main([])
        monkeypatch.undo()
        assert (code, asked) == (0, [])
        assert [status.tree for status in indexer.seen] == [tree]


def test_it_loads_no_numpy_and_no_library_of_a_parser() -> None:
    """The child does the work, so the daemon stays small for days."""
    code = (
        "import sys\n"
        "from ish.interfaces import daemon\n"
        "from ish import bootstrap\n"
        "bootstrap.build_indexer()\n"
        "print(*sorted(sys.modules))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    loaded = done.stdout.split()
    assert "ish.interfaces.daemon" in loaded
    apart = ("numpy", "tree_sitter", "yaml", "pypdfium2", "docling")
    assert not [name for name in loaded if name.startswith(apart)]
